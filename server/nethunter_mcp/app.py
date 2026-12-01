"""MCP server for Kali NetHunter: root shell, background jobs and file access inside the chroot.

Streamable HTTP, bearer token on every request, client address limited to MCP_ALLOW_CIDRS.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import time
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations

from . import __version__, execs
from .audit import AuditLog
from .auth import BearerAuth
from .config import Config
from .jobs import JobError, Jobs
from .netguard import NetGuard

log = logging.getLogger("nethunter_mcp")
STARTED = time.time()
TOOL_NAMES = ("run", "job_start", "job_list", "job_output", "job_stop", "read_file", "write_file", "status")
MAX_COMMAND = 100_000
MAX_WRITE = 5_000_000
# MCP clients (Claude Code: 60 s by default) give up on a tool call after about a minute, so
# `run` answers within PROMOTE_AFTER_S: with the result, or by handing the command to the job
# system. timeout_s stays the kill deadline either way.
RUN_MAX_S = 600
PROMOTE_AFTER_S = 45.0
RUN_SPOOL_CAP = 256 * 1024 * 1024  # stdout+stderr bytes a run may write before it is promoted
RUN_POLL_S = 0.05
SIGNALS = {"TERM": signal.SIGTERM, "INT": signal.SIGINT, "KILL": signal.SIGKILL, "HUP": signal.SIGHUP}


def _int(value: Any, name: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise ToolError(f"{name} must be an integer between {lo} and {hi}")
    return value


def _command(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ToolError("command must be a non-empty string")
    if len(value) > MAX_COMMAND or "\x00" in value:
        raise ToolError("command too long or contains a NUL byte")
    return value


def _path(value: Any, name: str = "path") -> Path:
    if not isinstance(value, str) or not value.startswith("/") or "\x00" in value:
        raise ToolError(f"{name} must be an absolute path")
    return Path(value)


def _cwd(value: Any) -> str | None:
    if value is None:
        return None
    p = _path(value, "cwd")
    if not p.is_dir():
        raise ToolError(f"cwd is not a directory: {p}")
    return str(p)


def _file_size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


def _spool_size(d: Path) -> int:
    return _file_size(d / "stdout.log") + _file_size(d / "stderr.log")


def build(cfg: Config) -> tuple[MCPServer, Jobs, AuditLog]:
    audit = AuditLog(cfg.audit_log)
    jobs = Jobs(cfg.state_dir)
    mcp = MCPServer(
        name="nethunter-mcp",
        version=__version__,
        instructions=(
            "Root shell on a Kali NetHunter phone (OnePlus 11), inside the Kali chroot. "
            "`run` waits at most 45 s. If the command is still running then, `run` returns "
            "promoted=true with a job_id and the output so far, and the command continues as a "
            "job until it exits or its timeout_s passes: follow it with `job_output` (stream "
            "stdout or stderr, offset from stdout_next_offset/stderr_next_offset) and end it with "
            "`job_stop`. Use `job_start` for work you know is long or never exits by itself "
            "(scans, captures, listeners, msfconsole resource scripts). Commands run "
            "non-interactively with no TTY and no stdin: pass flags such as -y, and never start "
            "a program that waits for keyboard input. Android's own commands live under /system/bin."
        ),
    )
    exec_hint = ToolAnnotations(destructive_hint=True, idempotent_hint=False, open_world_hint=True, read_only_hint=False)
    read_hint = ToolAnnotations(read_only_hint=True, open_world_hint=False)

    @mcp.tool(annotations=exec_hint)
    async def run(command: str, timeout_s: int = 60, cwd: str | None = None) -> dict[str, Any]:
        """Run a bash command as root in the Kali chroot and wait up to 45 s for it.

        Finished in time: returns exit_code, stdout, stderr and duration_s. Long output keeps
        its first and last part (truncated=true). When timeout_s (1-600) passes, the whole
        process tree is killed and timed_out=true is returned with the output so far.
        Still running at 45 s: returns promoted=true, job_id, the stdout/stderr so far and
        stdout_next_offset/stderr_next_offset. The command keeps running as a job (killed at
        timeout_s); follow it with job_output(job_id, offset, stream="stdout" or "stderr")."""
        command = _command(command)
        timeout = _int(timeout_s, "timeout_s", 1, RUN_MAX_S)
        workdir = _cwd(cwd)
        audit.write("run", "start", command=command, cwd=workdir, timeout_s=timeout)
        try:
            job_id, d, proc = await asyncio.to_thread(jobs.start_run, command, workdir, timeout)
        except Exception as exc:
            audit.write("run", "error", command=command, reason=f"{type(exc).__name__}: {exc}")
            raise ToolError(f"could not run command ({type(exc).__name__}: {exc})") from None
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        promote_at = min(float(timeout), PROMOTE_AFTER_S)
        outcome = "ok"
        try:
            while not (d / "rc").exists():
                elapsed = loop.time() - t0
                if elapsed >= timeout:
                    outcome = "timeout"
                    break
                if elapsed >= promote_at:
                    outcome = "promoted"
                    break
                if _spool_size(d) > RUN_SPOOL_CAP:
                    outcome = "output_limit"
                    break
                await asyncio.sleep(RUN_POLL_S)
        except asyncio.CancelledError:
            await asyncio.to_thread(jobs.kill_run, job_id, proc)
            jobs.discard(job_id)
            raise
        duration = loop.time() - t0

        if outcome == "promoted":
            sizes = {s: _file_size(d / f"{s}.log") for s in ("stdout", "stderr")}
            info = await asyncio.to_thread(jobs.promote, job_id)
            out = {
                "promoted": True, "job_id": job_id, "state": info["state"],
                "stdout": execs.capture_file(d / "stdout.log", cfg.max_output, sizes["stdout"]).text(),
                "stderr": execs.capture_file(d / "stderr.log", cfg.max_output, sizes["stderr"]).text(),
                "stdout_next_offset": sizes["stdout"], "stderr_next_offset": sizes["stderr"],
                "duration_s": round(duration, 2), "timeout_s": timeout, "kill_at": info["kill_at"],
                "hint": f"Still running after {PROMOTE_AFTER_S:.0f} s, now job {job_id}. Follow it with "
                        "job_output(job_id, offset=stdout_next_offset, stream='stdout'); "
                        "stderr likewise. job_stop ends it.",
            }
            audit.write("run", "promoted", command=command, job_id=job_id, duration_s=round(duration, 2))
            return out

        if outcome in ("timeout", "output_limit"):
            await asyncio.to_thread(jobs.kill_run, job_id, proc)
            exit_code: int | None = -9
        else:
            try:
                exit_code = int((d / "rc").read_text().strip())
            except (OSError, ValueError):
                exit_code = None
        result = execs.RunResult(exit_code, execs.capture_file(d / "stdout.log", cfg.max_output),
                                 execs.capture_file(d / "stderr.log", cfg.max_output),
                                 outcome == "timeout", duration)
        jobs.discard(job_id)
        audit.write("run", outcome, command=command, exit_code=exit_code, duration_s=round(duration, 2),
                    stdout_bytes=result.stdout.total, stderr_bytes=result.stderr.total)
        out = result.as_dict()
        if outcome == "output_limit":
            out["output_limit"] = True
        return out

    @mcp.tool(annotations=exec_hint)
    async def job_start(command: str, name: str | None = None, cwd: str | None = None) -> dict[str, Any]:
        """Start a bash command as root in the background and return at once with its job id.

        stdout and stderr go to one log, read with job_output. The job keeps running after this
        call and after a server restart, until it exits or job_stop ends it."""
        command = _command(command)
        workdir = _cwd(cwd)
        if name is not None and (not isinstance(name, str) or len(name) > 80):
            raise ToolError("name must be a string of at most 80 characters")
        try:
            info = await asyncio.to_thread(jobs.start, command, name, workdir)
        except Exception as exc:
            audit.write("job_start", "error", command=command, reason=f"{type(exc).__name__}: {exc}")
            raise ToolError(f"could not start job ({type(exc).__name__}: {exc})") from None
        audit.write("job_start", "ok", command=command, cwd=workdir, job_id=info["id"], pid=info["pid"])
        return info

    @mcp.tool(annotations=read_hint)
    async def job_list(limit: int = 20) -> dict[str, Any]:
        """List background jobs, newest first. state is running, exited (with exit_code) or
        killed (ended by a signal or by a reboot)."""
        lim = _int(limit, "limit", 1, 200)
        found = await asyncio.to_thread(jobs.list, lim)
        audit.write("job_list", "ok", count=len(found))
        return {"jobs": found}

    @mcp.tool(annotations=read_hint)
    async def job_output(job_id: str, offset: int | None = None, max_bytes: int = 20_000,
                         stream: str | None = None) -> dict[str, Any]:
        """Read a job's output. With no offset: the last max_bytes. To follow a job, pass the
        next_offset from the previous call as offset; only new output comes back.
        A job_start job has one combined output (omit stream). A promoted run keeps stdout and
        stderr apart: stream="stdout" (default) or "stderr", each with its own offsets."""
        size = _int(max_bytes, "max_bytes", 1, cfg.max_output * 2)
        off = None if offset is None else _int(offset, "offset", 0, 2**62)
        try:
            out = await asyncio.to_thread(jobs.output, job_id, off, size, stream)
        except JobError as exc:
            raise ToolError(str(exc)) from None
        audit.write("job_output", "ok", job_id=job_id, offset=out["offset"], bytes=out["next_offset"] - out["offset"])
        return out

    @mcp.tool(annotations=exec_hint)
    async def job_stop(job_id: str, signal_name: str = "TERM") -> dict[str, Any]:
        """Stop a job: send signal_name (TERM, INT, HUP or KILL) to its whole process group,
        then KILL if it is still alive 5 s later. Returns the job's final state."""
        if signal_name not in SIGNALS:
            raise ToolError(f"signal_name must be one of {', '.join(SIGNALS)}")
        try:
            info = await asyncio.to_thread(jobs.stop, job_id, SIGNALS[signal_name])
        except JobError as exc:
            raise ToolError(str(exc)) from None
        audit.write("job_stop", "ok", job_id=job_id, signal=signal_name, state=info["state"])
        return info

    @mcp.tool(annotations=read_hint)
    async def read_file(path: str, offset: int = 0, max_bytes: int = 60_000) -> dict[str, Any]:
        """Read a file in the Kali chroot as text (invalid UTF-8 is replaced). Returns content,
        size and next_offset; pass next_offset as offset to continue a large file."""
        p = _path(path)
        off = _int(offset, "offset", 0, 2**62)
        size = _int(max_bytes, "max_bytes", 1, cfg.max_output * 2)

        def _read() -> dict[str, Any]:
            with p.open("rb") as fh:
                total = os.fstat(fh.fileno()).st_size
                fh.seek(off)
                data = fh.read(size)
            return {"path": str(p), "content": data.decode("utf-8", "replace"), "size": total,
                    "offset": off, "next_offset": off + len(data), "eof": off + len(data) >= total}

        try:
            out = await asyncio.to_thread(_read)
        except OSError as exc:
            audit.write("read_file", "error", path=str(p), reason=str(exc))
            raise ToolError(f"read failed: {exc.strerror or exc}") from None
        audit.write("read_file", "ok", path=str(p), offset=off, bytes=out["next_offset"] - off)
        return out

    @mcp.tool(annotations=exec_hint)
    async def write_file(path: str, content: str, append: bool = False, mode: str | None = None) -> dict[str, Any]:
        """Write text to a file in the Kali chroot (created if missing; parent directory must
        exist). append=true adds to the end. mode is an optional octal string such as "755"."""
        p = _path(path)
        if not isinstance(content, str) or len(content) > MAX_WRITE:
            raise ToolError(f"content must be a string of at most {MAX_WRITE} characters")
        bits = None
        if mode is not None:
            try:
                bits = int(str(mode), 8)
            except ValueError:
                raise ToolError("mode must be an octal string such as 644") from None
            if not 0 <= bits <= 0o7777:
                raise ToolError("mode out of range")

        def _write() -> int:
            data = content.encode("utf-8")
            with p.open("ab" if append else "wb") as fh:
                fh.write(data)
            if bits is not None:
                os.chmod(p, bits)
            return len(data)

        try:
            written = await asyncio.to_thread(_write)
        except OSError as exc:
            audit.write("write_file", "error", path=str(p), reason=str(exc))
            raise ToolError(f"write failed: {exc.strerror or exc}") from None
        audit.write("write_file", "ok", path=str(p), bytes=written, append=append, mode=mode)
        return {"path": str(p), "bytes_written": written, "size": p.stat().st_size}

    @mcp.tool(annotations=read_hint)
    async def status() -> dict[str, Any]:
        """Server health: version, uptime, kernel, Kali release, network interfaces, running jobs."""
        out: dict[str, Any] = {"version": __version__, "uptime_s": int(time.time() - STARTED),
                               "uid": os.getuid(), "kernel": os.uname().release}
        try:
            rel = dict(line.split("=", 1) for line in Path("/etc/os-release").read_text().splitlines() if "=" in line)
            out["os"] = rel.get("PRETTY_NAME", "").strip('"') + " " + rel.get("VERSION_ID", "").strip('"')
        except OSError:
            out["os"] = "unknown"
        try:
            res = await execs.run("ip -br addr show up", timeout=10, cwd="/", max_output=8000)
            out["interfaces"] = res.stdout.text().splitlines()
        except Exception as exc:
            out["interfaces_error"] = type(exc).__name__
        all_jobs = await asyncio.to_thread(jobs.list, 200)
        out["jobs_running"] = [{"id": j["id"], "name": j["name"]} for j in all_jobs if j["state"] == "running"]
        if cfg.warnings:
            out["warnings"] = cfg.warnings
        return out

    return mcp, jobs, audit


def asgi_app(cfg: Config):
    mcp, _, _ = build(cfg)
    app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        host=cfg.host,
        # The Host header is the phone's LAN address, which DHCP can change. A DNS-rebinding
        # page cannot supply the bearer token, and NetGuard limits who can connect at all.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return NetGuard(BearerAuth(app, cfg.token), cfg.allow_cidrs)


def main() -> None:
    import uvicorn

    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = Config.load()
    for w in cfg.warnings:
        log.warning(w)
    log.info("nethunter-mcp %s on http://%s:%d/mcp, clients allowed from %s", __version__, cfg.host,
             cfg.port, ", ".join(str(n) for n in cfg.allow_cidrs))
    uvicorn.run(asgi_app(cfg), host=cfg.host, port=cfg.port, log_level="info",
                proxy_headers=False, server_header=False, access_log=True,
                # Without a limit, shutdown waits forever on a client's open connection, so a
                # restart hangs while Claude Code is connected.
                timeout_graceful_shutdown=5)


if __name__ == "__main__":
    main()
