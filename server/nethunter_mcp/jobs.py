"""Background jobs: long-running commands (scans, captures, listeners) that outlive a tool call.

Everything about a job is on disk under <state_dir>/jobs/<id>/, so jobs survive a server
restart and can still be listed, read and stopped afterwards:
  meta.json   id, name, command, cwd, pid, process start time, start epoch
  output.log  combined stdout+stderr
  rc          exit code, written when the command ends on its own
"""

from __future__ import annotations

import json
import os
import re
import secrets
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

    def _dir(self, job_id: str) -> Path:
        if not isinstance(job_id, str) or not JOB_ID.match(job_id):
            raise JobError("bad job id")
        d = self.root / job_id
        if not (d / "meta.json").exists():
            raise JobError(f"no such job: {job_id}")
        return d

    def start(self, command: str, name: str | None, cwd: str | None) -> dict[str, Any]:
        job_id = f"{int(time.time()):x}{secrets.token_hex(2)}"
        d = self.root / job_id
        d.mkdir(mode=0o700)
        log, rc = d / "output.log", d / "rc"
        proc = subprocess.Popen(
            [BASH, "-c", WRAPPER, "nh-job", command, str(log), str(rc)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            cwd=cwd or ENV["HOME"], env=ENV, start_new_session=True,
        )
        threading.Thread(target=proc.wait, daemon=True).start()  # reap it when it ends
        meta = {
            "id": job_id, "name": name or command[:60], "command": command, "cwd": cwd or ENV["HOME"],
            "pid": proc.pid, "start_time": _start_time(proc.pid), "started": round(time.time(), 3),
        }
        (d / "meta.json").write_text(json.dumps(meta))
        return self.info(job_id)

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
        try:
            out["output_bytes"] = (d / "output.log").stat().st_size
        except OSError:
            out["output_bytes"] = 0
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

    def output(self, job_id: str, offset: int | None, max_bytes: int) -> dict[str, Any]:
        """offset=None: the last max_bytes. Otherwise max_bytes starting at offset."""
        log = self._dir(job_id) / "output.log"
        size = log.stat().st_size if log.exists() else 0
        start = max(0, size - max_bytes) if offset is None else min(max(0, offset), size)
        data = b""
        if size:
            with log.open("rb") as fh:
                fh.seek(start)
                data = fh.read(max_bytes)
        info = self.info(job_id)
        return {
            "id": job_id, "state": info["state"], "exit_code": info.get("exit_code"),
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
