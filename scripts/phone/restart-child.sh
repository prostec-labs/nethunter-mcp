#!/system/bin/sh
# Android side (root), fed over stdin by scripts/restart.sh: `su -c 'sh -s [check]'`.
# Kills the server so its supervise.sh loop starts it again with fresh code and config. Pids are
# checked against /proc/<pid>/cmdline first, so a stale pid file never kills something else.
# Prints: restarted | restart-pending | running | down | nosupervisor
MNT="$(readlink -f /data/local/nhsystem/kalifs)"
RUN="$MNT/var/lib/nethunter-mcp/run"
mode="${1:-restart}"
PORT="$(grep '^MCP_PORT=' "$MNT/etc/nethunter-mcp.env" 2>/dev/null | cut -d= -f2)"
PORT_HEX=$(printf '%04X' "${PORT:-8765}")
isnum() { case "$1" in ''|*[!0-9]*) return 1 ;; *) return 0 ;; esac; }
cmdline() { tr '\0' ' ' < "/proc/$1/cmdline" 2>/dev/null; }
# up <pid>: still the supervised child and listening on its port (config loaded, imports done).
up() {
  [ "$(cat "$RUN/server.pid" 2>/dev/null)" = "$1" ] || return 1
  case "$(cmdline "$1")" in *"-m nethunter_mcp.app"*) ;; *) return 1 ;; esac
  grep -q ":$PORT_HEX 00000000:0000 0A" /proc/net/tcp 2>/dev/null
}
stable() { up "$1" && sleep 3 && up "$1"; }
s=$(cat "$RUN/server.supervisor.pid" 2>/dev/null)
if ! isnum "$s"; then echo nosupervisor; exit 0; fi
case "$(cmdline "$s")" in *"supervise.sh server "*) ;; *) echo nosupervisor; exit 0 ;; esac
c=$(cat "$RUN/server.pid" 2>/dev/null)
if [ "$mode" = check ]; then
  if isnum "$c" && stable "$c"; then echo running; else echo down; fi
  exit 0
fi
if isnum "$c"; then
  case "$(cmdline "$c")" in *"-m nethunter_mcp.app"*) kill "$c" 2>/dev/null ;; esac
fi
i=0
while [ "$i" -lt 75 ]; do
  sleep 1; i=$((i + 1))
  n=$(cat "$RUN/server.pid" 2>/dev/null)
  isnum "$n" && [ "$n" != "$c" ] || continue
  if stable "$n"; then echo restarted; exit 0; fi
  i=$((i + 3))
done
echo restart-pending
