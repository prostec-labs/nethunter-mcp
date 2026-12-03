# nethunter-mcp

MCP server on a rooted OnePlus 11 (CPH2449, OxygenOS 16, KernelSU, NetHunter kernel
`5.15.206-android13-dragonw1nd+`). It runs **inside the Kali NetHunter chroot** as root and gives
an agent a shell there. Modelled on `phone-mcp`, minus Termux and the Cloudflare tunnel.

```
Agent ──HTTP, LAN only──▶ phone:8765 ──▶ NetGuard (client IP in MCP_ALLOW_CIDRS, else 403)
                                          └▶ BearerAuth (MCP_TOKEN, else 401)
                                              └▶ nethunter-mcp (Streamable HTTP, stateless)
                                                  └▶ bash as root in /data/local/nhsystem/kali-arm64
```

## Quick reference (from the Mac, repo root, phone on USB)

| Task | Command |
|---|---|
| Unit tests | `uv venv .venv && uv pip install -r server/requirements.txt pytest httpx && .venv/bin/pytest -q tests` |
| Deploy code + boot script | `scripts/deploy.sh` then `scripts/restart.sh` |
| Restart / start the server | `scripts/restart.sh` |
| End-to-end check | `scripts/smoke.sh` (Wi-Fi) or `adb forward tcp:8765 tcp:8765 && scripts/smoke.sh http://127.0.0.1:8765/mcp` |
| Register with Claude Code | `scripts/connect-claude.sh` (Wi-Fi) or `scripts/connect-claude.sh --usb` |
| Token to clipboard (other clients) | `scripts/copy-token.sh` |
| New token | `scripts/rotate-token.sh`, then `scripts/connect-claude.sh` again |
| Logs | `scripts/logs.sh server\|boot\|sshd\|audit [lines]` |
| SSH into Kali | `ssh -p 8022 root@<phone wlan0 IP>` (key only), or `adb forward tcp:8022 tcp:8022` then port 8022 on `127.0.0.1` |
| Run a script in Kali | `scripts/kali-run.sh <script.sh>` |

Client settings: URL `http://<phone wlan0 IP>:8765/mcp`, transport Streamable HTTP, header
`Authorization: Bearer <MCP_TOKEN>`.

## Tools

| Tool | What it does |
|---|---|
| `run(command, timeout_s=60, cwd=None)` | bash as root in Kali; waits up to 45 s. Finished: `exit_code`, `stdout`, `stderr`. Still running: `promoted: true`, `job_id`, output so far and `stdout_next_offset`/`stderr_next_offset`; it continues as a job. `timeout_s` (max 600) kills the whole process tree either way. |
| `job_start(command, name=None, cwd=None)` | Same, in the background. Returns a job id at once. Survives a server restart. |
| `job_list(limit=20)` | Jobs, newest first: `running`, `exited` (+`exit_code`) or `killed`. |
| `job_output(job_id, offset=None, max_bytes=20000, stream=None)` | Tail of the job's log, or everything since `offset` (pass back `next_offset` to follow). A promoted `run` keeps `stream="stdout"` (default) and `"stderr"` apart. |
| `job_stop(job_id, signal_name="TERM")` | Signal the job's process group; KILL after 5 s. |
| `read_file(path, offset=0, max_bytes=60000)` | Read a file as text. |
| `write_file(path, content, append=False, mode=None)` | Write a file. |
| `status()` | Version, uptime, kernel, Kali release, interfaces, running jobs. |

**Client timeout.** MCP clients give up on a tool call after about a minute (Claude Code: 60 s
by default), and a result that arrives later is lost. So `run` never holds a call longer than
45 s: a command still running then is promoted to a job (`kind: "run"` in `job_list`), whose
output is on the phone and survives a Wi-Fi drop or a server restart; its `timeout_s` deadline
is re-armed after a restart. Do not raise the client's limit (`MCP_TOOL_TIMEOUT`) instead: it
is global to every MCP server and keeps an idle HTTP request open for the whole command.
Before promotion a run may write 256 MB of output; past that it is killed (`output_limit`).

Commands have no TTY and no stdin. Android's own binaries are at `/system/bin` inside the chroot.
Output per stream is capped at `MAX_OUTPUT_BYTES` (first and last half kept).

## Security model

This server is a root shell. What guards it:

- **Network.** It listens on `0.0.0.0` so a new DHCP address changes nothing, but `NetGuard`
  answers 403 to any client outside `MCP_ALLOW_CIDRS` (set at install to loopback + the Wi-Fi
  subnet the phone was on: `192.168.99.0/24`). Mobile data and other Wi-Fi networks the phone
  joins are refused. To allow another subnet, edit `/etc/nethunter-mcp.env` in the chroot and run
  `scripts/restart.sh`.
- **Token.** Every request needs `Authorization: Bearer <MCP_TOKEN>` (43 chars, constant-time compare).
- **Plain HTTP.** Anyone who can sniff the LAN between agent and phone can read the token.
  Use it on a network you trust, or use `--usb`.
- **Audit.** Every call goes to `/var/log/nethunter-mcp/audit.jsonl` (mode 600) with the full
  command and exit code, never the output. Rotated at 10 MB.

## SSH

Optional OpenSSH inside the chroot, on `SSH_PORT` (8022) when that is set in
`/etc/nethunter-mcp.env`. The boot script runs it under its own supervisor (`supervise.sh sshd`),
next to the MCP server.

- **Config:** `scripts/phone/sshd_config`, standalone: Kali's `/etc/ssh/sshd_config`, which allows
  root password login, is not read.
- **Login:** root by key only (`/root/.ssh/authorized_keys`). Passwords are refused.
- **Who may connect:** `AllowUsers` is built from `MCP_ALLOW_CIDRS` at start, so the same list
  guards both services. IPv4 only.
- **Apply a change** (port, CIDRs, `sshd_config`): `kill $(cat /var/lib/nethunter-mcp/run/sshd.pid)`
  in the chroot; the supervisor starts it again within 2 s. Open sessions stay up.
- **Turn it off:** remove `SSH_PORT`, then `kill $(cat /var/lib/nethunter-mcp/run/sshd.supervisor.pid)`.
- **Reboot verified 2026-12-03:** `ssh nethunter` and the MCP endpoint both answered 52 s after `adb reboot`, with no unlock.
- **Set up 2026-12-03:** the Mac logs in with `~/.ssh/id_ed25519_nethunter` (`ssh nethunter`, or
  `ssh nethunter-usb` after `adb forward`).

## Files on the phone

| Path | Contents |
|---|---|
| `/data/adb/service.d/nethunter-mcp.sh` | Android-side boot script (copy of `scripts/phone/boot-service.sh`) |
| `/data/local/tmp/nethunter-mcp-boot.log` | Its log |
| chroot `/opt/nethunter-mcp/` | Code, `scripts/phone/`, `.venv` |
| chroot `/etc/nethunter-mcp.env` | `MCP_TOKEN` + settings (see `.env.example`), mode 600 |
| chroot `/var/log/nethunter-mcp/` | `server.log`, `sshd.log` (rotated at 5 MB), `audit.jsonl` |
| chroot `/var/lib/nethunter-mcp/` | `jobs/<id>/{meta.json,output.log,rc}`, `run/*.pid` |

The chroot is `/data/local/nhsystem/kali-arm64` (`kalifs` symlink).

## First-time setup (done 2026-11-30)

1. `scripts/deploy.sh`
2. `scripts/kali-run.sh scripts/phone/install-deps.sh` (about 1 minute; prebuilt wheels, no compiler)
3. `scripts/kali-run.sh scripts/phone/init-secrets.sh` (token + allowed subnet; phone must be on Wi-Fi)
4. `scripts/restart.sh`
5. `scripts/smoke.sh`

The chroot must be mounted for steps 2-3: open the NetHunter app once, or run
`adb shell su -c 'sh /data/adb/service.d/nethunter-mcp.sh'` after step 1.

## Boot and persistence

KernelSU runs `/data/adb/service.d/nethunter-mcp.sh` at boot. It waits for `boot_completed`,
mounts the chroot the way NetHunter's `bootkali_init` does (same mount points, so the NetHunter
app sees the chroot as started), takes the `nethunter-mcp` wake lock, and starts
`supervise.sh` inside the chroot (and a second one for `sshd` when `SSH_PORT` is set). The supervisor restarts the server 2 s after it exits, backing
off to 60 s. It needs no unlock: `/data/local` and `/data/adb` are available before first unlock.

- **Stopping the chroot in the NetHunter app** (`killkali`) kills the server and all jobs.
  Run `scripts/restart.sh` afterwards.
- **Wake lock.** Keeps the CPU awake with the screen off so the server answers and jobs keep
  running; it costs battery. Release: `adb shell su -c 'echo nethunter-mcp > /sys/power/wake_unlock'`.
- **Reboot verified 2026-12-01:** `adb reboot` → `boot_completed` in 31 s → 401 from the LAN endpoint in 37 s, started by KernelSU with no manual step.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Connection times out from the Mac | Mac and phone are on different subnets with no route (2026-11-30: Mac `192.168.22.2`, phone `192.168.99.230`). Join the same Wi-Fi, or allow the route on the router and add the Mac's subnet to `MCP_ALLOW_CIDRS`, or use `--usb`. |
| 403 `forbidden` | Client address not in `MCP_ALLOW_CIDRS`. |
| 401 `unauthorized` | Wrong or rotated token: `scripts/connect-claude.sh`. |
| `scripts/restart.sh` exits 3 | `scripts/logs.sh server` and `scripts/logs.sh boot`. |
