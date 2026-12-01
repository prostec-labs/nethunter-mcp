# Sourced by the Mac-side scripts. Everything adb returns is treated as untrusted: a compromised
# phone controls every byte of it.
KALIFS=/data/local/nhsystem/kalifs
BB=/system/xbin/busybox_nh
KALI_ENV="/usr/bin/env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LANG=C.UTF-8"

# untrusted: filter stdin for display. Drops terminal control characters, keeps newlines and
# tabs, and replaces invalid UTF-8, so phone output can't drive the terminal.
untrusted() {
  python3 -I -c '
import sys, unicodedata
for raw in sys.stdin.buffer:
    line = raw.decode("utf-8", "replace")
    sys.stdout.write("".join(c for c in line if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf")))
    sys.stdout.flush()
'
}

# phone_token: print the phone's MCP_TOKEN, only if it is a well-formed token. Use in $(...).
phone_token() {
  local t
  t="$(adb shell su -c "'grep ^MCP_TOKEN= $KALIFS/etc/nethunter-mcp.env'" | tr -d '\r' | cut -d= -f2- | head -n 1)"
  if ! [[ "$t" =~ ^[A-Za-z0-9_-]{32,128}$ ]]; then
    echo "phone returned a malformed MCP_TOKEN (${#t} chars); refusing to use it" >&2
    return 1
  fi
  printf '%s' "$t"
}

# phone_url: print http://<wlan0 address>:<port>/mcp, only if both parts are well-formed.
phone_url() {
  local ip port
  ip="$(adb shell ip -4 -o addr show dev wlan0 | tr -d '\r' | awk '{print $4}' | cut -d/ -f1 | head -n 1)"
  port="$(adb shell su -c "'grep ^MCP_PORT= $KALIFS/etc/nethunter-mcp.env'" | tr -d '\r' | cut -d= -f2- | head -n 1)"
  [[ "$ip" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || { echo "phone has no Wi-Fi IPv4 address" >&2; return 1; }
  [[ "${port:=8765}" =~ ^[0-9]{4,5}$ ]] || { echo "malformed MCP_PORT from phone" >&2; return 1; }
  printf 'http://%s:%s/mcp' "$ip" "$port"
}
