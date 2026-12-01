"""Append-only JSONL audit log: every tool call, with the command in clear and never its output."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_BYTES = 10 * 1024 * 1024
MAX_FIELD = 4000


class AuditLog:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, tool: str, status: str, **fields: Any) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "epoch": round(time.time(), 3),
            "tool": tool,
            "status": status,
        }
        for key, val in fields.items():
            if val is None:
                continue
            if isinstance(val, str) and len(val) > MAX_FIELD:
                entry[f"{key}_sha256"] = hashlib.sha256(val.encode("utf-8", "replace")).hexdigest()
                entry[f"{key}_len"] = len(val)
                val = val[:MAX_FIELD]
            entry[key] = val
        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._lock:
            try:
                if self.path.stat().st_size > MAX_BYTES:
                    os.replace(self.path, self.path.with_suffix(self.path.suffix + ".1"))
            except FileNotFoundError:
                pass
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, line.encode("utf-8", "replace"))
            finally:
                os.close(fd)
        return entry
