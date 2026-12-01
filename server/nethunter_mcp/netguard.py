"""ASGI middleware: drop connections whose client address is outside MCP_ALLOW_CIDRS.

The server listens on every interface so it keeps working when DHCP hands the phone a new
address. This check is what keeps it "local network only": a client on the mobile-data
interface, or on some other Wi-Fi the phone joined, is refused before the token is looked at.
"""

from __future__ import annotations

import ipaddress
import json
import logging

log = logging.getLogger("nethunter_mcp.netguard")


class NetGuard:
    def __init__(self, app, networks):
        self.app = app
        self.networks = list(networks)

    def allowed(self, host: str | None) -> bool:
        if not host:
            return False
        try:
            addr = ipaddress.ip_address(host)
        except ValueError:
            return False
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        return any(addr.version == n.version and addr in n for n in self.networks)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        client = scope.get("client")
        host = client[0] if client else None
        if self.allowed(host):
            return await self.app(scope, receive, send)
        log.warning("403 client %s not in MCP_ALLOW_CIDRS", host)
        if scope["type"] != "http":
            return
        body = json.dumps({"error": "forbidden"}).encode()
        await send({
            "type": "http.response.start",
            "status": 403,
            "headers": [(b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode())],
        })
        await send({"type": "http.response.body", "body": body})
