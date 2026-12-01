#!/bin/bash
# supervise.sh <name> <command...>   (runs inside the Kali chroot)
# Restart loop: runs the command, appends its output to /var/log/nethunter-mcp/<name>.log and
# restarts it when it exits (2 s, backing off to 60 s if it keeps dying within 30 s). Rotates the
# log at 5 MB. Child pid in /var/lib/nethunter-mcp/run/<name>.pid: killing the child restarts
# it; killing the supervisor (TERM) stops both.
set -u
name="$1"; shift
LOGDIR=/var/log/nethunter-mcp
RUN=/var/lib/nethunter-mcp/run
LOG="$LOGDIR/$name.log"
mkdir -p "$LOGDIR" "$RUN"
chmod 700 "$LOGDIR" /var/lib/nethunter-mcp
echo $$ > "$RUN/$name.supervisor.pid"
child=""
# Remove the pid files only if they are still ours: a replacement supervisor may already own them.
cleanup() {
  [ -n "$child" ] && kill "$child" 2>/dev/null
  [ "$(cat "$RUN/$name.pid" 2>/dev/null)" = "$child" ] && rm -f "$RUN/$name.pid"
  [ "$(cat "$RUN/$name.supervisor.pid" 2>/dev/null)" = "$$" ] && rm -f "$RUN/$name.supervisor.pid"
  exit 0
}
trap cleanup TERM INT HUP
delay=2
while true; do
  if [ -f "$LOG" ] && [ "$(stat -c %s "$LOG")" -gt 5242880 ]; then mv -f "$LOG" "$LOG.1"; fi
  echo "$(date '+%Y-%m-%dT%H:%M:%S%z') supervise[$name]: start" >> "$LOG"
  started=$(date +%s)
  "$@" >> "$LOG" 2>&1 < /dev/null &
  child=$!
  echo "$child" > "$RUN/$name.pid"
  wait "$child"; rc=$?
  [ "$(cat "$RUN/$name.pid" 2>/dev/null)" = "$child" ] && rm -f "$RUN/$name.pid"
  child=""
  ran=$(( $(date +%s) - started ))
  if [ "$ran" -lt 30 ]; then delay=$(( delay * 2 > 60 ? 60 : delay * 2 )); else delay=2; fi
  echo "$(date '+%Y-%m-%dT%H:%M:%S%z') supervise[$name]: exited rc=$rc after ${ran}s; restart in ${delay}s" >> "$LOG"
  sleep "$delay"
done
