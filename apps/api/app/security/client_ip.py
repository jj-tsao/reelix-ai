"""Resolve the real client IP for rate limiting.

The Space runs uvicorn with ``--proxy-headers --forwarded-allow-ips="*"`` so access
logs show the client address. With ``"*"`` uvicorn takes the *leftmost*
X-Forwarded-For entry, which the client can set itself when the proxy appends to
an existing header. That is fine for logs but not for a rate-limit key, so here we
take the entry appended by the outermost trusted proxy instead: ``hosts[-hops]``.
"""

from __future__ import annotations

from starlette.types import Scope


def _forwarded_hosts(scope: Scope) -> list[str]:
    values = [
        v.decode("latin-1")
        for k, v in scope.get("headers") or []
        if k.lower() == b"x-forwarded-for"
    ]
    return [h.strip() for h in ",".join(values).split(",") if h.strip()]


def client_ip(scope: Scope, trusted_proxy_hops: int = 1) -> str:
    if trusted_proxy_hops > 0:
        hosts = _forwarded_hosts(scope)
        if len(hosts) >= trusted_proxy_hops:
            return hosts[-trusted_proxy_hops]
    client = scope.get("client")
    return client[0] if client else "unknown"
