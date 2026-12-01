"""Background jobs: long-running commands (scans, captures, listeners) that outlive a tool call.

Everything about a job is on disk under <state_dir>/jobs/<id>/, so jobs survive a server
restart and can still be listed, read and stopped afterwards:
  meta.json   id, name, command, cwd, pid, process start time, start epoch
  output.log  combined stdout+stderr
  rc          exit code, written when the command ends on its own

`run` uses the same layout with separate streams (kind "run"):
  pending.json  meta while the `run` call is still waiting; renamed to meta.json on promotion
  stdout.log, stderr.log
  timed_out     present if the kill deadline (kill_at) ended it
A finished, unpromoted run's directory is deleted. Without meta.json a directory is not a job.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .execs import BASH, ENV, kill_group

JOB_ID = re.compile(r"^[a-z0-9]{6,20}$")
# $1 command, $2 log, $3 rc. The rc file appears atomically, only if the command ended by itself.
WRAPPER = '/bin/bash -c "$1" >"$2" 2>&1 </dev/null; echo $? >"$3.tmp"; mv "$3.tmp" "$3"'
# $1 command, $2 stdout, $3 stderr, $4 rc.
RUN_WRAPPER = '/bin/bash -c "$1" >"$2" 2>"$3" </dev/null; echo $? >"$4.tmp"; mv "$4.tmp" "$4"'
STREAMS = ("stdout", "stderr")


class JobError(RuntimeError):
    pass


def _start_time(pid: int) -> str | None:
    """Kernel start time of a pid (clock ticks since boot): tells a job from a reused pid."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    return stat.rsplit(")", 1)[-1].split()[19]


def _alive(pid: int, start: str | None) -> bool:
    if Path("/proc/self/stat").exists():
        now = _start_time(pid)
        return now is not None and (start is None or now == start)
    try:  # no procfs (development on macOS)
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class Jobs:
    def __init__(self, state_dir: Path):
        self.root = state_dir / "jobs"
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        self._sweep()

    def _dir(self, job_id: str) -> Path:
        if not isinstance(job_id, str) or not JOB_ID.match(job_id):
            raise JobError("bad job id")
        d = self.root / job_id
        if not (d / "meta.json").exists():
            raise JobError(f"no such job: {job_id}")
        return d

    def _spawn(self, wrapper: str, label: str, args: list[str], cwd: str | None) -> tuple[str, Path, subprocess.Popen]:
        job_id = f"{int(time.time()):x}{secrets.token_hex(2)}"
        d = self.root / job_id
        d.mkdir(mode=0o700)
        proc = subprocess.Popen(
            [BASH, "-c", wrapper, label, *[a if isinstance(a, str) else str(d / a[0]) for a in args]],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            cwd=cwd or ENV["HOME"], env=ENV, start_new_session=True,
        )
        threading.Thread(target=proc.wait, daemon=True).start()  # reap it when it ends
        return job_id, d, proc

    def start(self, command: str, name: str | None, cwd: str | None) -> dict[str, Any]:
        job_id, d, proc = self._spawn(WRAPPER, "nh-job", [command, ("output.log",), ("rc",)], cwd)
        meta = {
            "id": job_id, "name": name or command[:60], "command": command, "cwd": cwd or ENV["HOME"],
            "pid": proc.pid, "start_time": _start_time(proc.pid), "started": round(time.time(), 3),
        }
        (d / "meta.json").write_text(json.dumps(meta))
        return self.info(job_id)

    # --- `run` support: a run is a job that only becomes visible if it is promoted ---

    def start_run(self, command: str, cwd: str | None, timeout_s: int) -> tuple[str, Path, subprocess.Popen]:
        job_id, d, proc = self._spawn(RUN_WRAPPER, "nh-run",
                                      [command, ("stdout.log",), ("stderr.log",), ("rc",)], cwd)
        now = time.time()
        meta = {
            "id": job_id, "name": "run: " + command[:55], "command": command, "cwd": cwd or ENV["HOME"],
            "pid": proc.pid, "start_time": _start_time(proc.pid), "started": round(now, 3),
            "kind": "run", "timeout_s": timeout_s, "kill_at": round(now + timeout_s, 3),
        }
        (d / "pending.json").write_text(json.dumps(meta))
        return job_id, d, proc

    def promote(self, job_id: str) -> dict[str, Any]:
        """Make a still-running `run` a job (visible to job_list/job_output) and arm its deadline."""
        d = self.root / job_id
        os.replace(d / "pending.json", d / "meta.json")
        self._arm(job_id)
        return self.info(job_id)

    def kill_run(self, job_id: str, proc: subprocess.Popen, wait: float = 2.0) -> None:
        kill_group(proc.pid, signal.SIGKILL)
        deadline = time.time() + wait
        while proc.returncode is None and time.time() < deadline:
            time.sleep(0.02)

    def discard(self, job_id: str) -> None:
        if JOB_ID.match(job_id):
            shutil.rmtree(self.root / job_id, ignore_errors=True)

    def _arm(self, job_id: str) -> None:
        meta = json.loads((self.root / job_id / "meta.json").read_text())
        delay = max(0.0, meta["kill_at"] - time.time())
        t = threading.Timer(delay, self._expire, args=(job_id,))
        t.daemon = True
        t.start()

    def _expire(self, job_id: str) -> None:
        d = self.root / job_id
        try:
            meta = json.loads((d / "meta.json").read_text())
        except (OSError, ValueError):
            return
        if not (d / "rc").exists() and _alive(meta["pid"], meta.get("start_time")):
            (d / "timed_out").touch()
            kill_group(meta["pid"], signal.SIGKILL)

    def _sweep(self) -> None:
        """At startup: a run left pending by a restart becomes a job if still alive, else is
        deleted; every promoted run that is still alive gets its kill deadline back."""
        for d in self.root.iterdir():
            if not JOB_ID.match(d.name):
                continue
            try:
                pending = d / "pending.json"
                if pending.exists():
                    meta = json.loads(pending.read_text())
                    if (d / "rc").exists() or not _alive(meta["pid"], meta.get("start_time")):
                        shutil.rmtree(d, ignore_errors=True)
                        continue
                    os.replace(pending, d / "meta.json")
                meta = json.loads((d / "meta.json").read_text())
                if meta.get("kind") == "run" and not (d / "rc").exists() and _alive(meta["pid"], meta.get("start_time")):
                    self._arm(d.name)
            except (OSError, ValueError, KeyError):
                continue

    def info(self, job_id: str) -> dict[str, Any]:
        d = self._dir(job_id)
        meta = json.loads((d / "meta.json").read_text())
        out: dict[str, Any] = {k: meta[k] for k in ("id", "name", "command", "pid", "started")}
        rc = d / "rc"
        if rc.exists():
            out["state"] = "exited"
            try:
                out["exit_code"] = int(rc.read_text().strip())
            except ValueError:
                out["exit_code"] = None
            out["ended"] = round(rc.stat().st_mtime, 3)
        elif _alive(meta["pid"], meta.get("start_time")):
            out["state"] = "running"
        else:
            out["state"] = "killed"  # stopped by a signal, or the phone rebooted
            if (d / "timed_out").exists():
                out["timed_out"] = True

        def size(name: str) -> int:
            try:
                return (d / name).stat().st_size
            except OSError:
                return 0

        if meta.get("kind") == "run":
            out.update(kind="run", timeout_s=meta["timeout_s"], kill_at=meta["kill_at"],
                       stdout_bytes=size("stdout.log"), stderr_bytes=size("stderr.log"))
            out["output_bytes"] = out["stdout_bytes"] + out["stderr_bytes"]
        else:
            out["output_bytes"] = size("output.log")
        return out

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        ids = sorted((p.name for p in self.root.iterdir() if JOB_ID.match(p.name)), reverse=True)
        out = []
        for job_id in ids[:limit]:
            try:
                out.append(self.info(job_id))
            except (JobError, OSError, ValueError, KeyError):
                continue
        return out

    def output(self, job_id: str, offset: int | None, max_bytes: int, stream: str | None = None) -> dict[str, Any]:
        """offset=None: the last max_bytes. Otherwise max_bytes starting at offset.
        A promoted `run` has separate streams: stream is "stdout" (default) or "stderr"."""
        d = self._dir(job_id)
        is_run = json.loads((d / "meta.json").read_text()).get("kind") == "run"
        if is_run:
            stream = stream or "stdout"
            if stream not in STREAMS:
                raise JobError('stream must be "stdout" or "stderr" for a promoted run')
            log = d / f"{stream}.log"
        else:
            if stream not in (None, "output"):
                raise JobError("this job has one combined output; omit stream")
            stream, log = "output", d / "output.log"
        size = log.stat().st_size if log.exists() else 0
        start = max(0, size - max_bytes) if offset is None else min(max(0, offset), size)
        data = b""
        if size:
            with log.open("rb") as fh:
                fh.seek(start)
                data = fh.read(max_bytes)
        info = self.info(job_id)
        return {
            "id": job_id, "state": info["state"], "exit_code": info.get("exit_code"), "stream": stream,
            **({"timed_out": True} if info.get("timed_out") else {}),
            "output": data.decode("utf-8", "replace"),
            "offset": start, "next_offset": start + len(data), "size": size,
        }

    def stop(self, job_id: str, sig: int = signal.SIGTERM, grace: float = 5.0) -> dict[str, Any]:
        d = self._dir(job_id)
        meta = json.loads((d / "meta.json").read_text())
        pid, start = meta["pid"], meta.get("start_time")
        if not (d / "rc").exists() and _alive(pid, start):
            kill_group(pid, sig)
            deadline = time.time() + grace
            while time.time() < deadline and _alive(pid, start):
                time.sleep(0.1)
            if _alive(pid, start):
                kill_group(pid, signal.SIGKILL)
                time.sleep(0.2)
        return self.info(job_id)
