#!/bin/bash
# One-time, inside the Kali chroot: create /etc/nethunter-mcp.env with a fresh MCP_TOKEN and
# the current Wi-Fi subnet as the only non-loopback network allowed to connect.
# Never prints the token.
set -euo pipefail
umask 077
ENV=/etc/nethunter-mcp.env
if [ -f "$ENV" ]; then
  echo "$ENV exists; left alone"
else
  token="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
  cidr="$(ip -4 -o addr show dev wlan0 | awk '{print $4}' | head -n 1)"
  net="$(python3 -c 'import ipaddress,sys; print(ipaddress.ip_network(sys.argv[1], strict=False))' "${cidr:?wlan0 has no IPv4 address: connect Wi-Fi first}")"
  sed -e "s|^MCP_TOKEN=.*|MCP_TOKEN=$token|" -e "s|^MCP_ALLOW_CIDRS=.*|MCP_ALLOW_CIDRS=127.0.0.0/8,$net|" \
    /opt/nethunter-mcp/.env.example > "$ENV"
  unset token
  echo "created $ENV with a new MCP_TOKEN"
fi
chmod 600 "$ENV"
grep '^MCP_ALLOW_CIDRS=' "$ENV"
