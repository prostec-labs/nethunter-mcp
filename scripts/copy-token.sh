#!/usr/bin/env bash
# Copy the current MCP_TOKEN from the phone to the macOS clipboard without printing it.
set -euo pipefail
. "$(dirname "$0")/lib/phone-safe.sh"
tok="$(phone_token)"
printf '%s' "$tok" | pbcopy
echo "MCP_TOKEN copied to clipboard (${#tok} chars). Server URL: $(phone_url)"
unset tok
