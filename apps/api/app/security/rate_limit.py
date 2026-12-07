"""Per-IP rate limiting (slowapi / limits, in-process memory).

Two tiers, both keyed on the real client IP (see client_ip.py):

* default: every non-exempt request counts. Generous; normal browsing never hits it.
* strict:  requests without a bearer token, plus every 401 response. Once an IP
  exhausts it, all of its non-exempt requests get 429 until the window rolls over.
  This is what throttles scanners: they never hold a valid token.

Exempt: ``GET /health`` and ``/`` (HF health checks) and CORS preflight (OPTIONS).

Implemented as a pure ASGI middleware rather than slowapi's decorator/middleware so
that it (a) can count 401 *responses*, and (b) never buffers the response body,
which keeps the SSE endpoints (/discovery/explore, */why) streaming.
"""

from __future__ import annotations

import json
import logging
import math
import time

from limits import parse
from slowapi import Limiter
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.deps.supabase_client import parse_bearer

from .client_ip import client_ip
from .config import SecurityConfig

log = logging.getLogger(__name__)

EXEMPT_PATHS = frozenset({"/", "/health"})


class RateLimitMiddleware:
    def __init__(self, app: ASGIApp, config: SecurityConfig) -> None:
        self.app = app
        self.config = config
        # slowapi owns the storage + strategy; key_func is unused because we pass
        # the identifier explicitly (we need it before routing).
        self.limiter = Limiter(
            key_func=lambda request: "unused",
            storage_uri="memory://",
            strategy="moving-window",
        )
        self.default = parse(config.default_limit)
        self.strict = parse(config.strict_limit)

    @property
    def _rl(self):
        return self.limiter.limiter

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or not self.config.rate_limit_enabled
            or scope.get("method") == "OPTIONS"
            or scope.get("path") in EXEMPT_PATHS
        ):
            await self.app(scope, receive, send)
            return

        ip = client_ip(scope, self.config.trusted_proxy_hops)
        auth = next(
            (v.decode("latin-1") for k, v in scope.get("headers") or [] if k.lower() == b"authorization"),
            None,
        )
        has_bearer = parse_bearer(auth) is not None

        if has_bearer:
            allowed = self._rl.test(self.strict, "strict", ip)
        else:
            allowed = self._rl.hit(self.strict, "strict", ip)
        if not allowed:
            await self._reject(send, ip, self.strict, "strict")
            return
        if not self._rl.hit(self.default, "default", ip):
            await self._reject(send, ip, self.default, "default")
            return

        async def send_wrapper(message: Message) -> None:
            if (
                has_bearer
                and message["type"] == "http.response.start"
                and message["status"] == 401
            ):
                self._rl.hit(self.strict, "strict", ip)
            await send(message)

        await self.app(scope, receive, send_wrapper)

    async def _reject(self, send: Send, ip: str, limit, tier: str) -> None:
        reset_at, _remaining = self._rl.get_window_stats(limit, tier, ip)
        retry_after = max(1, math.ceil(reset_at - time.time()))
        log.warning("rate limited ip=%s tier=%s retry_after=%ss", ip, tier, retry_after)
        body = json.dumps(
            {"error": {"code": "rate_limited", "message": "Too many requests"}}
        ).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 429,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"retry-after", str(retry_after).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
