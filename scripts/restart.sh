#!/usr/bin/env bash
# Restart the MCP server on the phone (its supervisor starts it again within ~2 s). If nothing is
# running (chroot stopped from the NetHunter app, or never started), runs the boot script, which
# mounts the chroot and starts the supervisor. Exit 3 if the server is not confirmed up.
set -euo pipefail
cd "$(dirname "$0")/.."
ask() { adb shell "su -c 'sh -s $1'" < scripts/phone/restart-child.sh | tr -d '\r' || echo adb-failed; }
out="$(ask restart)"
if [ "$out" = nosupervisor ]; then
  echo "no supervisor running; starting via the boot script"
  adb shell su -c "'sh /data/adb/service.d/nethunter-mcp.sh'"
  out=down
  for _ in $(seq 1 20); do
    out="$(ask check)"
    [ "$out" = running ] && break
    sleep 2
  done
fi
case "$out" in
  restarted|running) echo "server: $out" ;;
  restart-pending|down) echo "server: $out (see scripts/logs.sh)" >&2; exit 3 ;;
  *) echo "server: unexpected reply from phone (${#out} bytes)" >&2; exit 1 ;;
esac
