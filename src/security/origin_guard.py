"""Reject requests that did not come from the HUD on this machine.

Two checks, for HTTP and websockets alike:

- Host header must name this machine. Without it, a web page can use DNS
  rebinding to point its own domain at 127.0.0.1 and talk to the server as
  if it were same-origin, including running read: commands.
- Origin header, when present, must be the HUD itself (same host list, same
  port). Browsers always send Origin on cross-site POSTs and websocket
  handshakes, so this stops any other site from driving /transcribe or
  reading /ws. Clients that send no Origin (curl, the test client) are
  not browsers and are allowed.
"""
from urllib.parse import urlsplit

from starlette.responses import PlainTextResponse

from src.config import settings
from src.security.audit import audit

DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}


def _host_of(host_header: str) -> str | None:
    try:
        return urlsplit(f"//{host_header}").hostname
    except ValueError:
        return None


def _allowed_hosts() -> set[str]:
    return {h.lower().strip("[]") for h in settings.ALLOWED_HOSTS}


def host_allowed(host_header: str | None) -> bool:
    host = _host_of(host_header or "")
    return host is not None and host.lower() in _allowed_hosts()


def origin_allowed(origin: str | None, server_port: int | None) -> bool:
    if origin is None:
        return True
    try:
        parts = urlsplit(origin)
        port = parts.port or DEFAULT_PORTS.get(parts.scheme)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    if parts.hostname.lower() not in _allowed_hosts():
        return False
    return server_port is None or port == server_port


class OriginGuard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        server = scope.get("server")
        port = server[1] if server else None

        reason = None
        if not host_allowed(headers.get("host")):
            reason = "host"
        elif not origin_allowed(headers.get("origin"), port):
            reason = "origin"

        if reason is None:
            return await self.app(scope, receive, send)

        audit.log_event("request.blocked", {"reason": reason, "path": scope.get("path", "")})
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        response = PlainTextResponse("Forbidden", status_code=403)
        await response(scope, receive, send)
