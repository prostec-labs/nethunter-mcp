#!/usr/bin/env bash
# End-to-end check from this Mac over the LAN (or pass a URL, e.g. after `adb forward`):
# no token -> 401, token -> initialize + 8 tools, `run id` -> uid=0. Prints no token.
set -euo pipefail
. "$(dirname "$0")/lib/phone-safe.sh"
url="${1:-$(phone_url)}"
tok="$(phone_token)"
H=(-H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream')
rpc() { curl -sS --noproxy '*' --max-time 20 "${H[@]}" -H "Authorization: Bearer $tok" -d "$1" "$url"; }
fail=0
check() { if [ "$2" = "$3" ]; then echo "ok    $1"; else echo "FAIL  $1 (got: $(printf '%s' "$2" | untrusted | head -c 200))"; fail=1; fi; }
echo "url   $url"
check "no token -> 401" "$(curl -sS --noproxy '*' --max-time 10 -o /dev/null -w '%{http_code}' "${H[@]}" -d '{}' "$url")" 401
check "wrong token -> 401" "$(curl -sS --noproxy '*' --max-time 10 -o /dev/null -w '%{http_code}' "${H[@]}" -H 'Authorization: Bearer wrong' -d '{}' "$url")" 401
init='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"smoke","version":"0"}}}'
check "initialize" "$(rpc "$init" | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["result"]["serverInfo"]["name"])')" nethunter-mcp
check "8 tools" "$(rpc '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' | python3 -I -c 'import json,sys; print(len(json.load(sys.stdin)["result"]["tools"]))')" 8
call='{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"run","arguments":{"command":"id -u; . /etc/os-release; echo $ID"}}}'
check "run as root in Kali" "$(rpc "$call" | python3 -I -c 'import json,sys; r=json.load(sys.stdin)["result"]; print((r.get("structuredContent") or json.loads(r["content"][0]["text"]))["stdout"].split())')" "['0', 'kali']"
unset tok
exit $fail
