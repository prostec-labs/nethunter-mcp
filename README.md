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
| Logs | `scripts/logs.sh server\|boot\|audit [lines]` |
| Run a script in Kali | `scripts/kali-run.sh <script.sh>` |

Client settings: URL `http://<phone wlan0 IP>:8765/mcp`, transport Streamable HTTP, header
`Authorization: Bearer <MCP_TOKEN>`.

## Tools

| Tool | What it does |
|---|---|
| `run(command, timeout_s=60, cwd=None)` | bash as root in Kali; waits. Returns `exit_code`, `stdout`, `stderr`. Timeout (max 600 s) kills the whole process tree and returns the output so far. |
| `job_start(command, name=None, cwd=None)` | Same, in the background. Returns a job id at once. Survives a server restart. |
| `job_list(limit=20)` | Jobs, newest first: `running`, `exited` (+`exit_code`) or `killed`. |
| `job_output(job_id, offset=None, max_bytes=20000)` | Tail of the job's log, or everything since `offset` (pass back `next_offset` to follow). |
| `job_stop(job_id, signal_name="TERM")` | Signal the job's process group; KILL after 5 s. |
| `read_file(path, offset=0, max_bytes=60000)` | Read a file as text. |
| `write_file(path, content, append=False, mode=None)` | Write a file. |
| `status()` | Version, uptime, kernel, Kali release, interfaces, running jobs. |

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

## Files on the phone

| Path | Contents |
|---|---|
| `/data/adb/service.d/nethunter-mcp.sh` | Android-side boot script (copy of `scripts/phone/boot-service.sh`) |
| `/data/local/tmp/nethunter-mcp-boot.log` | Its log |
| chroot `/opt/nethunter-mcp/` | Code, `scripts/phone/`, `.venv` |
| chroot `/etc/nethunter-mcp.env` | `MCP_TOKEN` + settings (see `.env.example`), mode 600 |
| chroot `/var/log/nethunter-mcp/` | `server.log` (rotated at 5 MB), `audit.jsonl` |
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
`supervise.sh` inside the chroot. The supervisor restarts the server 2 s after it exits, backing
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
