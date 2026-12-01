#!/bin/bash
# Start the MCP server in the foreground, inside the Kali chroot (used by supervise.sh).
set -euo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LANG=C.UTF-8
export PYTHONPATH=/opt/nethunter-mcp/server PYTHONUNBUFFERED=1
cd /opt/nethunter-mcp
exec .venv/bin/python -m nethunter_mcp.app
