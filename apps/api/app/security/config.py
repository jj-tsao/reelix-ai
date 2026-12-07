"""Security-related runtime flags, read from the environment once at app creation."""

from __future__ import annotations

import os
from dataclasses import dataclass

_TRUE = {"1", "true", "yes", "on"}


def _flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in _TRUE


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class SecurityConfig:
    # Swagger / ReDoc / openapi.json. Off unless ENABLE_DOCS=true (set it locally).
    # Also gates verbose 422 bodies: when the schema is public anyway, field-level
    # validation detail is useful; when it's hidden, don't leak it through errors.
    enable_docs: bool = False

    # Rate limits (limits-library syntax). Per client IP, in-process memory.
    rate_limit_enabled: bool = True
    default_limit: str = "300/minute"  # all non-exempt traffic
    strict_limit: str = "30/minute"  # unauthenticated requests + 401 responses

    # How many proxy hops sit in front of the app and append to X-Forwarded-For.
    # The client IP used for rate limiting is the entry the outermost trusted
    # proxy appended, i.e. hosts[-TRUSTED_PROXY_HOPS]. 0 = ignore the header.
    trusted_proxy_hops: int = 1

    @classmethod
    def from_env(cls) -> "SecurityConfig":
        return cls(
            enable_docs=_flag("ENABLE_DOCS"),
            rate_limit_enabled=_flag("RATE_LIMIT_ENABLED", True),
            default_limit=os.getenv("RATE_LIMIT_DEFAULT", cls.default_limit),
            strict_limit=os.getenv("RATE_LIMIT_STRICT", cls.strict_limit),
            trusted_proxy_hops=max(0, _int("TRUSTED_PROXY_HOPS", cls.trusted_proxy_hops)),
        )
