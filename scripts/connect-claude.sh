#!/usr/bin/env bash
# Register the phone's MCP server with Claude Code on this Mac (user scope), without printing
# the token. Rerun after rotating the token or when the phone's Wi-Fi address changes.
#   scripts/connect-claude.sh         over Wi-Fi (Mac and phone must be able to reach each other)
#   scripts/connect-claude.sh --usb   over the USB cable (adb forward; rerun after replugging)
set -euo pipefail
. "$(dirname "$0")/lib/phone-safe.sh"
if [ "${1:-}" = --usb ]; then
  port="$(phone_url | sed -E 's|.*:([0-9]+)/mcp|\1|')"
  adb forward "tcp:$port" "tcp:$port" >/dev/null
  url="http://127.0.0.1:$port/mcp"
else
  url="$(phone_url)"
fi
tok="$(phone_token)"
claude mcp remove --scope user nethunter >/dev/null 2>&1 || true
claude mcp add --transport http --scope user nethunter "$url" --header "Authorization: Bearer $tok" >/dev/null
unset tok
echo "registered 'nethunter' -> $url (user scope). Check with: claude mcp list"
