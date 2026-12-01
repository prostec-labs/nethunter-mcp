"""Run one command as root inside the Kali chroot and wait for it (bounded output, hard timeout)."""

from __future__ import annotations

import asyncio
import os
import signal
from dataclasses import dataclass

BASH = "/bin/bash"
# The server is started from an Android boot script, so build the environment explicitly
# rather than inheriting Android's.
ENV = {
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "HOME": "/root",
    "USER": "root",
    "LOGNAME": "root",
    "SHELL": BASH,
    "TERM": "dumb",
    "LANG": "C.UTF-8",
    "DEBIAN_FRONTEND": "noninteractive",
}


class Capture:
    """Keeps the first and last `limit/2` bytes of a stream and counts the rest."""

    def __init__(self, limit: int):
        self.half = max(1, limit // 2)
        self.head = bytearray()
        self.tail = bytearray()
        self.total = 0

    def feed(self, chunk: bytes) -> None:
        self.total += len(chunk)
        room = self.half - len(self.head)
        if room > 0:
            self.head += chunk[:room]
            chunk = chunk[room:]
        if chunk:
            self.tail += chunk
            if len(self.tail) > self.half:
                del self.tail[: len(self.tail) - self.half]

    @property
    def truncated(self) -> bool:
        return self.total > len(self.head) + len(self.tail)

    def text(self) -> str:
        head = self.head.decode("utf-8", "replace")
        if not self.tail:
            return head
        tail = self.tail.decode("utf-8", "replace")
        if not self.truncated:
            return head + tail
        dropped = self.total - len(self.head) - len(self.tail)
        return f"{head}\n[... {dropped} bytes omitted ...]\n{tail}"


def capture_file(path, limit: int, size: int | None = None) -> Capture:
    """A Capture of the first `size` bytes of a file (default: all of it), read head and tail
    only, so a large spool file is never loaded whole."""
    cap = Capture(limit)
    try:
        with open(path, "rb") as fh:
            total = os.fstat(fh.fileno()).st_size if size is None else size
            if total <= 2 * cap.half:
                cap.feed(fh.read(total))
            else:
                cap.head = bytearray(fh.read(cap.half))
                fh.seek(total - cap.half)
                cap.tail = bytearray(fh.read(cap.half))
                cap.total = total
    except FileNotFoundError:
        pass
    return cap


@dataclass
class RunResult:
    exit_code: int | None
    stdout: Capture
    stderr: Capture
    timed_out: bool
    duration_s: float

    def as_dict(self) -> dict:
        out = {
            "exit_code": self.exit_code,
            "stdout": self.stdout.text(),
            "stderr": self.stderr.text(),
            "duration_s": round(self.duration_s, 2),
        }
        if self.timed_out:
            out["timed_out"] = True
        if self.stdout.truncated or self.stderr.truncated:
            out["truncated"] = True
        return out


async def _pump(stream: asyncio.StreamReader, cap: Capture) -> None:
    while chunk := await stream.read(65536):
        cap.feed(chunk)


def kill_group(pid: int, sig: int = signal.SIGKILL) -> bool:
    try:
        os.killpg(pid, sig)
        return True
    except (ProcessLookupError, PermissionError):
        return False


async def run(command: str, *, timeout: float, cwd: str | None, max_output: int) -> RunResult:
    loop = asyncio.get_running_loop()
    started = loop.time()
    proc = await asyncio.create_subprocess_exec(
        BASH, "-c", command,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd or ENV["HOME"],
        env=ENV,
        start_new_session=True,  # own process group, so a timeout kills the whole tree
    )
    out, err = Capture(max_output), Capture(max_output)
    pumps = [asyncio.ensure_future(_pump(proc.stdout, out)), asyncio.ensure_future(_pump(proc.stderr, err))]
    timed_out = False
    try:
        await asyncio.wait_for(proc.wait(), timeout)
    except asyncio.TimeoutError:
        timed_out = True
        kill_group(proc.pid)
        await proc.wait()
    except asyncio.CancelledError:
        kill_group(proc.pid)
        raise
    finally:
        # A daemonised grandchild can keep the pipes open; don't wait for it.
        _, pending = await asyncio.wait(pumps, timeout=2)
        for p in pending:
            p.cancel()
    return RunResult(proc.returncode, out, err, timed_out, loop.time() - started)
