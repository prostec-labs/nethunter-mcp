#!/bin/bash
# Start OpenSSH in the foreground, inside the Kali chroot (used by supervise.sh; the boot script
# starts it only when SSH_PORT is set in /etc/nethunter-mcp.env). Root may log in with a key
# from /root/.ssh/authorized_keys, and only from MCP_ALLOW_CIDRS, the MCP server's own list.
set -euo pipefail
ENV_FILE=/etc/nethunter-mcp.env
get() { sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1 | tr -d " \"'"; }
port="$(get SSH_PORT)"
cidrs="$(get MCP_ALLOW_CIDRS)"
[[ "$port" =~ ^[0-9]{2,5}$ ]] || { echo "SSH_PORT missing or malformed in $ENV_FILE" >&2; exit 1; }
cidrs="${cidrs:-127.0.0.0/8}"
allow=""
IFS=, read -ra nets <<< "$cidrs"
for n in "${nets[@]}"; do [ -n "$n" ] && allow+="root@$n "; done
mkdir -p /run/sshd && chmod 755 /run/sshd
[ -s /etc/ssh/ssh_host_ed25519_key ] || ssh-keygen -A
exec /usr/sbin/sshd -D -e -f /opt/nethunter-mcp/scripts/phone/sshd_config \
  -o "Port=$port" -o "AllowUsers=${allow% }"
