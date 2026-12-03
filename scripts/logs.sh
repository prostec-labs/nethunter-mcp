#!/usr/bin/env bash
# Show the tail of the phone-side logs: boot | server | sshd | audit (default: server). Optional line count.
set -euo pipefail
. "$(dirname "$0")/lib/phone-safe.sh"
n="${2:-40}"
[[ "$n" =~ ^[0-9]+$ ]] || { echo "line count must be a number" >&2; exit 2; }
case "${1:-server}" in
  boot) f=/data/local/tmp/nethunter-mcp-boot.log ;;
  server) f=$KALIFS/var/log/nethunter-mcp/server.log ;;
  sshd) f=$KALIFS/var/log/nethunter-mcp/sshd.log ;;
  audit) f=$KALIFS/var/log/nethunter-mcp/audit.jsonl ;;
  *) echo "usage: $0 [boot|server|sshd|audit] [lines]" >&2; exit 2 ;;
esac
adb shell su -c "'tail -n $n $f'" | untrusted
