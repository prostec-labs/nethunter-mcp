#!/usr/bin/env bash
# Copy the server code into the Kali chroot (/opt/nethunter-mcp) and install the boot script
# (/data/adb/service.d/nethunter-mcp.sh). Does not touch the token, logs, jobs or the venv, and
# restarts nothing (see scripts/restart.sh).
set -euo pipefail
cd "$(dirname "$0")/.."
. scripts/lib/phone-safe.sh
APP=$KALIFS/opt/nethunter-mcp
STAGE=/data/local/tmp/nethunter-mcp-deploy.tgz
tmp="$(mktemp "${TMPDIR:-/tmp}/nethunter-mcp.XXXXXX")"
trap 'rm -f "$tmp"' EXIT
COPYFILE_DISABLE=1 tar --exclude '__pycache__' --exclude '*.pyc' -czf "$tmp" \
  server/nethunter_mcp server/requirements.txt scripts/phone .env.example
adb push -q "$tmp" "$STAGE"
adb shell su -c "'mkdir -p $APP /data/adb/service.d && rm -rf $APP/server/nethunter_mcp && tar -xzf $STAGE -C $APP && chown -R 0:0 $APP && chmod 700 $APP && chmod 755 $APP/scripts/phone/*.sh && cp $APP/scripts/phone/boot-service.sh /data/adb/service.d/nethunter-mcp.sh && chmod 755 /data/adb/service.d/nethunter-mcp.sh; rm -f $STAGE'"
adb shell su -c "'cd $APP && find server scripts -type f | sort; ls -l /data/adb/service.d/nethunter-mcp.sh'" | untrusted
