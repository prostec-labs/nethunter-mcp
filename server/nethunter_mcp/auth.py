"""ASGI middleware: every HTTP request needs `Authorization: Bearer <MCP_TOKEN>`."""

from __future__ import annotations

import hmac
import json
import logging

log = logging.getLogger("nethunter_mcp.auth")


class BearerAuth:
    def __init__(self, app, token: str):
        if len(token) < 32:
            raise ValueError("token too short")
        self.app = app
        self._token = token.encode("utf-8")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return await self._deny(send, scope)
        values = [v for k, v in scope.get("headers", []) if k.lower() == b"authorization"]
        ok = False
        if len(values) == 1 and values[0][:7].lower() == b"bearer ":
            presented = values[0][7:].strip()
            ok = hmac.compare_digest(presented, self._token)
        if not ok:
            log.warning("401 %s %s", scope.get("method"), scope.get("path"))
            return await self._deny(send, scope)
        return await self.app(scope, receive, send)

    @staticmethod
    async def _deny(send, scope):
        if scope["type"] != "http":
            return
        body = json.dumps({"error": "unauthorized"}).encode()
        await send({
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"www-authenticate", b'Bearer realm="nethunter-mcp"'),
                (b"content-length", str(len(body)).encode()),
            ],
        })
        await send({"type": "http.response.body", "body": body})
