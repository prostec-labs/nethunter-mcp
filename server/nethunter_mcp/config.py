"""Configuration loaded from a KEY=VALUE env file (never executed as shell)."""

from __future__ import annotations

import ipaddress
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_ENV_FILE = Path("/etc/nethunter-mcp.env")
_LINE = re.compile(r"^\s*([A-Z][A-Z0-9_]*)\s*=\s*(.*?)\s*$")
Network = ipaddress.IPv4Network | ipaddress.IPv6Network


class ConfigError(RuntimeError):
    pass


def read_env_file(path: Path) -> dict[str, str]:
    """Parse a KEY=VALUE file. Quotes around values are stripped. No interpolation."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        m = _LINE.match(raw)
        if not m:
            continue
        key, val = m.group(1), m.group(2)
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
            val = val[1:-1]
        values[key] = val
    return values


def _int(env: dict[str, str], key: str, default: int, lo: int, hi: int) -> int:
    raw = env.get(key, "")
    if raw == "":
        return default
    try:
        val = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be an integer") from exc
    if not lo <= val <= hi:
        raise ConfigError(f"{key} must be between {lo} and {hi}")
    return val


def parse_cidrs(raw: str) -> list[Network]:
    nets: list[Network] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            nets.append(ipaddress.ip_network(part, strict=False))
        except ValueError as exc:
            raise ConfigError(f"MCP_ALLOW_CIDRS: bad network {part!r}") from exc
    if not nets:
        raise ConfigError("MCP_ALLOW_CIDRS is empty; nothing could connect")
    return nets


@dataclass
class Config:
    token: str
    host: str = "0.0.0.0"
    port: int = 8765
    # Client addresses allowed to connect at all (checked before the bearer token).
    allow_cidrs: list[Network] = field(default_factory=lambda: parse_cidrs("127.0.0.0/8"))
    state_dir: Path = Path("/var/lib/nethunter-mcp")
    audit_log: Path = Path("/var/log/nethunter-mcp/audit.jsonl")
    # Per-stream cap on output returned by one tool call (bytes).
    max_output: int = 60_000
    warnings: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, env_file: Path | None = None) -> "Config":
        env_file = Path(env_file or os.environ.get("MCP_ENV_FILE", DEFAULT_ENV_FILE))
        env = read_env_file(env_file)
        token = env.get("MCP_TOKEN", "")
        if len(token) < 32:
            raise ConfigError(f"MCP_TOKEN missing or shorter than 32 chars in {env_file}")
        cfg = cls(
            token=token,
            host=env.get("MCP_HOST", "0.0.0.0"),
            port=_int(env, "MCP_PORT", 8765, 1024, 65535),
            allow_cidrs=parse_cidrs(env.get("MCP_ALLOW_CIDRS", "127.0.0.0/8")),
            max_output=_int(env, "MAX_OUTPUT_BYTES", 60_000, 1_000, 2_000_000),
        )
        for key, attr in (("STATE_DIR", "state_dir"), ("AUDIT_LOG", "audit_log")):
            if env.get(key):
                setattr(cfg, attr, Path(os.path.expanduser(env[key])))
        if env_file.exists() and env_file.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            cfg.warnings.append(f"{env_file} is readable by group/other; run chmod 600 {env_file}")
        return cfg
