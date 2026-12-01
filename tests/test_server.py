import json
import secrets
import sys
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

from nethunter_mcp import app as appmod  # noqa: E402
from nethunter_mcp import execs  # noqa: E402
from nethunter_mcp.app import TOOL_NAMES, asgi_app  # noqa: E402
from nethunter_mcp.jobs import Jobs  # noqa: E402
from nethunter_mcp.config import Config, ConfigError  # noqa: E402
from nethunter_mcp.netguard import NetGuard  # noqa: E402

HDRS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "test", "version": "0"}}}


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setitem(execs.ENV, "HOME", str(tmp_path))
    monkeypatch.setitem(execs.ENV, "PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    env = tmp_path / "env"
    env.write_text(f"MCP_TOKEN={secrets.token_urlsafe(32)}\nMCP_ALLOW_CIDRS=127.0.0.0/8,192.168.99.0/24\n"
                   f"STATE_DIR={tmp_path}/state\nAUDIT_LOG={tmp_path}/audit.jsonl\n")
    env.chmod(0o600)
    return Config.load(env)


def client_for(cfg, addr="127.0.0.1"):
    return TestClient(asgi_app(cfg), base_url="http://192.168.99.230:8765", client=(addr, 50000))


@pytest.fixture
def client(cfg):
    with client_for(cfg) as c:
        yield c


def rpc(client, cfg, method, params=None, expect_error=False):
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": method, "params": params or {}},
                    headers={**HDRS, "Authorization": f"Bearer {cfg.token}"})
    assert r.status_code == 200, r.text
    return r.json()


def tool(client, cfg, name, args=None):
    res = rpc(client, cfg, "tools/call", {"name": name, "arguments": args or {}})["result"]
    if res.get("isError"):
        raise AssertionError(res["content"][0]["text"])
    return res.get("structuredContent") or json.loads(res["content"][0]["text"])


def tool_error(client, cfg, name, args):
    res = rpc(client, cfg, "tools/call", {"name": name, "arguments": args})
    if "error" in res:
        return res["error"]["message"]
    assert res["result"]["isError"], res
    return res["result"]["content"][0]["text"]


def test_auth_required(client, cfg):
    assert client.post("/mcp", json=INIT, headers=HDRS).status_code == 401
    assert client.post("/mcp", json=INIT, headers={**HDRS, "Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/").status_code == 401
    r = client.post("/mcp", json=INIT, headers={**HDRS, "Authorization": f"Bearer {cfg.token}"})
    assert r.status_code == 200 and r.json()["result"]["serverInfo"]["name"] == "nethunter-mcp"


@pytest.mark.parametrize("addr,ok", [("192.168.99.7", True), ("127.0.0.1", True), ("10.128.30.1", False),
                                     ("192.168.1.5", False), ("8.8.8.8", False), ("::ffff:192.168.99.7", True)])
def test_client_address_filter(cfg, addr, ok):
    with client_for(cfg, addr) as c:
        r = c.post("/mcp", json=INIT, headers={**HDRS, "Authorization": f"Bearer {cfg.token}"})
        assert r.status_code == (200 if ok else 403)


def test_netguard_rejects_garbage():
    g = NetGuard(None, Config(token="x" * 32).allow_cidrs)
    assert not g.allowed(None) and not g.allowed("") and not g.allowed("not-an-ip")


def test_tool_list(client, cfg):
    names = {t["name"] for t in rpc(client, cfg, "tools/list")["result"]["tools"]}
    assert names == set(TOOL_NAMES)


def test_run(client, cfg, tmp_path):
    out = tool(client, cfg, "run", {"command": "echo hi; echo err >&2; pwd; exit 3"})
    assert out["exit_code"] == 3 and out["stdout"].splitlines()[0] == "hi" and out["stderr"] == "err\n"
    assert Path(out["stdout"].splitlines()[1]).resolve() == tmp_path.resolve()
    assert tool(client, cfg, "run", {"command": "pwd", "cwd": "/usr"})["stdout"] == "/usr\n"
    entries = [json.loads(line) for line in cfg.audit_log.read_text().splitlines()]
    assert entries[0]["tool"] == "run" and entries[0]["command"].startswith("echo hi")
    assert all("hi\n" not in json.dumps(e.get("stdout", "")) for e in entries)


def test_run_timeout_kills_tree_and_keeps_output(client, cfg, tmp_path):
    marker = tmp_path / "late"
    t0 = time.time()
    out = tool(client, cfg, "run", {"command": f"echo early; (sleep 3; touch {marker}) & sleep 30", "timeout_s": 1})
    assert out["timed_out"] and out["stdout"] == "early\n" and time.time() - t0 < 10
    time.sleep(3.5)
    assert not marker.exists()


def test_run_truncates(client, cfg):
    out = tool(client, cfg, "run", {"command": "head -c 500000 /dev/zero | tr '\\0' a; echo END"})
    assert out["truncated"] and "bytes omitted" in out["stdout"] and out["stdout"].endswith("END\n")
    assert len(out["stdout"]) < cfg.max_output + 200


def test_run_validation(client, cfg):
    assert "command" in tool_error(client, cfg, "run", {"command": "  "})
    assert "timeout_s" in tool_error(client, cfg, "run", {"command": "true", "timeout_s": 601})
    assert "cwd" in tool_error(client, cfg, "run", {"command": "true", "cwd": "relative"})


def job_dirs(cfg):
    return sorted(p.name for p in (cfg.state_dir / "jobs").iterdir())


def wait_state(client, cfg, job_id, want, tries=100):
    for _ in range(tries):
        info = tool(client, cfg, "job_output", {"job_id": job_id, "offset": 0})
        if info["state"] == want:
            return info
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} never reached {want}: {info}")


def test_finished_run_leaves_nothing_behind(client, cfg):
    tool(client, cfg, "run", {"command": "echo x"})
    assert job_dirs(cfg) == [] and tool(client, cfg, "job_list")["jobs"] == []


def test_run_promotes_to_job_with_separate_streams(client, cfg, monkeypatch):
    monkeypatch.setattr(appmod, "PROMOTE_AFTER_S", 0.5)
    out = tool(client, cfg, "run", {"command": "echo start; echo warn >&2; sleep 1.5; echo done; echo bye >&2; exit 5"})
    assert out["promoted"] and out["state"] == "running" and out["timeout_s"] == 60
    assert out["stdout"] == "start\n" and out["stderr"] == "warn\n"
    assert out["stdout_next_offset"] == 6 and out["stderr_next_offset"] == 5
    jid = out["job_id"]
    assert tool(client, cfg, "job_list")["jobs"][0]["id"] == jid
    wait_state(client, cfg, jid, "exited")
    rest = tool(client, cfg, "job_output", {"job_id": jid, "offset": out["stdout_next_offset"]})
    assert rest["stream"] == "stdout" and rest["output"] == "done\n" and rest["exit_code"] == 5
    err = tool(client, cfg, "job_output", {"job_id": jid, "offset": out["stderr_next_offset"], "stream": "stderr"})
    assert err["stream"] == "stderr" and err["output"] == "bye\n"
    assert "stream" in tool_error(client, cfg, "job_output", {"job_id": jid, "stream": "output"})


def test_promoted_run_is_killed_at_its_deadline(client, cfg, monkeypatch, tmp_path):
    monkeypatch.setattr(appmod, "PROMOTE_AFTER_S", 0.3)
    marker = tmp_path / "late"
    out = tool(client, cfg, "run", {"command": f"(sleep 3; touch {marker}) & sleep 30", "timeout_s": 2})
    assert out["promoted"]
    info = wait_state(client, cfg, out["job_id"], "killed", tries=60)
    assert info["timed_out"]
    time.sleep(2)
    assert not marker.exists()


def test_regular_job_rejects_stream(client, cfg):
    job = tool(client, cfg, "job_start", {"command": "echo hi"})
    assert "omit stream" in tool_error(client, cfg, "job_output", {"job_id": job["id"], "stream": "stderr"})


def test_restart_rearms_deadline_and_adopts_pending_run(cfg):
    jobs = Jobs(cfg.state_dir)
    jid, d, proc = jobs.start_run("sleep 30", None, 1)
    # Server "restarts" while the run call is still waiting: the new Jobs adopts it as a job
    # and arms its kill deadline.
    Jobs(cfg.state_dir)
    assert (d / "meta.json").exists() and not (d / "pending.json").exists()
    for _ in range(40):
        if Jobs(cfg.state_dir).info(jid)["state"] == "killed":
            break
        time.sleep(0.1)
    info = Jobs(cfg.state_dir).info(jid)
    assert info["state"] == "killed" and info["timed_out"]
    # A pending run whose process is gone is simply removed.
    jid2, d2, proc2 = jobs.start_run("true", None, 60)
    proc2.wait()
    time.sleep(0.2)
    Jobs(cfg.state_dir)
    assert not d2.exists()


def test_job_lifecycle(client, cfg):
    job = tool(client, cfg, "job_start", {"command": "echo one; sleep 0.5; echo two; exit 4", "name": "t"})
    assert job["state"] == "running" and job["name"] == "t"
    first = tool(client, cfg, "job_output", {"job_id": job["id"], "offset": 0})
    for _ in range(50):
        info = tool(client, cfg, "job_output", {"job_id": job["id"], "offset": first["next_offset"]})
        if info["state"] == "exited":
            break
        time.sleep(0.1)
    assert info["state"] == "exited" and info["exit_code"] == 4
    assert tool(client, cfg, "job_output", {"job_id": job["id"]})["output"] == "one\ntwo\n"
    assert tool(client, cfg, "job_list")["jobs"][0]["id"] == job["id"]


def test_job_stop_kills_group(client, cfg, tmp_path):
    marker = tmp_path / "late"
    job = tool(client, cfg, "job_start", {"command": f"(sleep 2; touch {marker}) & sleep 60"})
    assert tool(client, cfg, "status")["jobs_running"][0]["id"] == job["id"]
    assert tool(client, cfg, "job_stop", {"job_id": job["id"]})["state"] == "killed"
    time.sleep(2.5)
    assert not marker.exists()
    assert "no such job" in tool_error(client, cfg, "job_stop", {"job_id": "abcdef12"})
    assert "bad job id" in tool_error(client, cfg, "job_output", {"job_id": "../../etc"})


def test_files(client, cfg, tmp_path):
    p = str(tmp_path / "f.txt")
    assert tool(client, cfg, "write_file", {"path": p, "content": "abc", "mode": "600"})["size"] == 3
    assert tool(client, cfg, "write_file", {"path": p, "content": "def", "append": True})["size"] == 6
    assert (tmp_path / "f.txt").stat().st_mode & 0o777 == 0o600
    out = tool(client, cfg, "read_file", {"path": p, "offset": 2, "max_bytes": 3})
    assert out["content"] == "cde" and out["next_offset"] == 5 and not out["eof"]
    assert "read failed" in tool_error(client, cfg, "read_file", {"path": str(tmp_path / "nope")})
    assert "absolute" in tool_error(client, cfg, "read_file", {"path": "etc/passwd"})


def test_config_errors(tmp_path):
    env = tmp_path / "e"
    env.write_text("MCP_TOKEN=short\n")
    with pytest.raises(ConfigError):
        Config.load(env)
    env.write_text(f"MCP_TOKEN={'a' * 40}\nMCP_ALLOW_CIDRS=banana\n")
    with pytest.raises(ConfigError):
        Config.load(env)
