#!/usr/bin/env bash
# Replace MCP_TOKEN on the phone, restart the server and confirm it is back. Prints no token.
# Afterwards rerun scripts/connect-claude.sh (or scripts/copy-token.sh for another client).
set -euo pipefail
cd "$(dirname "$0")/.."
tmp="$(mktemp)"; trap 'rm -f "$tmp"' EXIT
cat > "$tmp" <<'IN'
set -euo pipefail
umask 077
t="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
sed "s|^MCP_TOKEN=.*|MCP_TOKEN=$t|" /etc/nethunter-mcp.env > /etc/nethunter-mcp.env.new
mv /etc/nethunter-mcp.env.new /etc/nethunter-mcp.env
chmod 600 /etc/nethunter-mcp.env
echo "token replaced"
IN
scripts/kali-run.sh "$tmp"
scripts/restart.sh
