"""Who may call the HTTP API.

Signing a policy, resetting a kill switch and spending model tokens are not things a stranger should
be able to do, so every route needs a login except the ones listed in OPEN.

  BIMA_API_TOKEN set      send `Authorization: Bearer <token>`. An OpenAI-style client pointed at /llm
                          sends exactly that if you give it the token as its API key.
  BIMA_API_TOKEN not set  only this computer may call it (`bima serve` on a laptop keeps working with
                          no setup). Anything arriving over a network, Docker's included, is refused.

A web page you happen to visit can also reach localhost, so without a token the Host must be a local
name (stops DNS rebinding), and a browser request that changes something must come from this address.
"""
from __future__ import annotations

import hmac
import os
import re
from urllib.parse import urlparse

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

OPEN = re.compile(r"^/(health|metrics|docs|openapi\.json|agents/[^/]+/[^/]+/card)$")
LOOPBACK = {"127.0.0.1", "::1"}
LOCAL_NAMES = {"localhost", "127.0.0.1", "[::1]"}
MAX_BODY = 2_000_000


def _refusal(scope: Scope) -> JSONResponse | None:
    path, method = scope["path"], scope["method"]
    headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
    if OPEN.match(path) and method == "GET":
        return None
    if path == "/webhooks/github" and os.environ.get("BIMA_WEBHOOK_SECRET"):
        return None                                  # GitHub signs the body; the route checks it
    host, origin = headers.get("host", ""), headers.get("origin")
    if origin and method not in ("GET", "HEAD", "OPTIONS") and urlparse(origin).netloc != host:
        return JSONResponse({"detail": "cross-site request refused"}, 403)

    token = os.environ.get("BIMA_API_TOKEN", "")
    if token:
        got = headers.get("authorization", "")
        if hmac.compare_digest(got.encode(), f"Bearer {token}".encode()):
            return None
        return JSONResponse({"detail": "missing or invalid bearer token"}, 401, headers={"WWW-Authenticate": "Bearer"})

    client = (scope.get("client") or ("", 0))[0]
    if client in LOOPBACK and re.sub(r":\d+$", "", host) in LOCAL_NAMES:
        return None
    return JSONResponse({"detail": "set BIMA_API_TOKEN to use the API from another machine or through Docker"}, 503)


class TooLarge(Exception):
    pass


class ApiAuth:
    """Plain ASGI middleware, so it also covers the mounted /llm gateway."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        refusal = _refusal(scope)
        if refusal is not None:
            await refusal(scope, receive, send)
            return

        seen = 0
        too_large = started = False

        async def capped() -> Message:
            nonlocal seen, too_large
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > MAX_BODY:                      # counted as it arrives: Content-Length can lie
                too_large = True
                raise TooLarge
            return message

        async def tracked(message: Message) -> None:
            nonlocal started
            if too_large and not started:
                return                               # FastAPI turned TooLarge into a vague 400; ours is below
            started = True
            await send(message)

        try:
            await self.app(scope, capped, tracked)
        except TooLarge:
            if started:
                raise
        if too_large and not started:
            await JSONResponse({"detail": f"body over {MAX_BODY // 1_000_000} MB"}, 413)(scope, receive, send)
