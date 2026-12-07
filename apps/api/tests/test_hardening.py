"""Docs toggle, rate limiting, CORS, SSE pass-through and generic error bodies."""

from __future__ import annotations

import json

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from reelix_runtime.cache.ticket_store import Ticket

from app.security import SecurityConfig
from app.security.client_ip import client_ip

from .conftest import AUTH, BAD_AUTH, USER_ID, FakeLLM

ORIGIN = "https://reelixai.netlify.app"


# ---------------------------------------------------------------- docs toggle


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"])
def test_docs_hidden_by_default(client, path):
    assert client.get(path).status_code == 404


def test_docs_off_when_env_unset(monkeypatch):
    monkeypatch.delenv("ENABLE_DOCS", raising=False)
    assert SecurityConfig.from_env().enable_docs is False
    monkeypatch.setenv("ENABLE_DOCS", "true")
    assert SecurityConfig.from_env().enable_docs is True


def test_docs_available_when_enabled(make_app):
    app = make_app(SecurityConfig(enable_docs=True, rate_limit_enabled=False))
    c = TestClient(app)
    assert c.get("/docs").status_code == 200
    schema = c.get("/openapi.json").json()
    assert "BearerAuth" in schema["components"]["securitySchemes"]


# ---------------------------------------------------------------- health / CORS


def test_health_is_public(client):
    resp = client.get("/health")
    assert resp.status_code == 200 and resp.json()["status"] == "ok"


def test_cors_preflight_still_works(client):
    resp = client.options(
        "/discovery/explore",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == ORIGIN
    assert resp.headers["access-control-allow-credentials"] == "true"


def test_cors_on_401(client):
    resp = client.get("/v2/users/me/watchlist", headers={"Origin": ORIGIN})
    assert resp.status_code == 401
    assert resp.headers["access-control-allow-origin"] == ORIGIN


def test_cors_rejects_unknown_origin(client):
    resp = client.options(
        "/discovery/explore",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
    )
    assert "access-control-allow-origin" not in resp.headers


# ---------------------------------------------------------------- rate limiting


@pytest.fixture
def limited(make_app):
    app = make_app(
        SecurityConfig(
            enable_docs=False,
            rate_limit_enabled=True,
            default_limit="50/minute",
            strict_limit="5/minute",
        )
    )
    return TestClient(app, raise_server_exceptions=False)


def test_unauthenticated_requests_hit_strict_limit(limited):
    codes = [limited.get("/v2/users/me/watchlist").status_code for _ in range(7)]
    assert codes[:5] == [401] * 5
    assert codes[5:] == [429, 429]
    resp = limited.get("/v2/users/me/watchlist", headers={"Origin": ORIGIN})
    assert resp.status_code == 429
    assert int(resp.headers["retry-after"]) >= 1
    assert resp.json() == {"error": {"code": "rate_limited", "message": "Too many requests"}}
    # CORS wraps the limiter, so the browser can read the 429.
    assert resp.headers["access-control-allow-origin"] == ORIGIN


def test_unknown_paths_count_as_unauthenticated(limited):
    codes = [limited.get(f"/.env?x={i}").status_code for i in range(6)]
    assert codes[-1] == 429


def test_failed_auth_counts_toward_strict_limit(limited):
    codes = [limited.get("/v2/users/me/watchlist", headers=BAD_AUTH).status_code for _ in range(7)]
    assert codes[:5] == [401] * 5
    assert 429 in codes[5:]


def test_once_blocked_even_valid_tokens_wait(limited):
    for _ in range(5):
        limited.get("/v2/users/me/watchlist", headers=BAD_AUTH)
    assert limited.get("/v2/users/me/watchlist", headers=AUTH).status_code == 429


def test_authenticated_traffic_uses_generous_limit(limited):
    codes = [limited.get("/v2/users/me/watchlist", headers=AUTH).status_code for _ in range(50)]
    assert codes == [200] * 50
    assert limited.get("/v2/users/me/watchlist", headers=AUTH).status_code == 429


def test_health_and_preflight_exempt(limited):
    for _ in range(10):
        limited.get("/v2/users/me/watchlist")  # exhaust strict
    assert limited.get("/health").status_code == 200
    assert limited.get("/").status_code == 200
    pre = limited.options(
        "/discovery/explore",
        headers={"Origin": ORIGIN, "Access-Control-Request-Method": "POST"},
    )
    assert pre.status_code == 200


def test_limits_are_per_client_ip(limited):
    a = {"X-Forwarded-For": "198.51.100.1"}
    b = {"X-Forwarded-For": "198.51.100.2"}
    for _ in range(6):
        limited.get("/v2/users/me/watchlist", headers=a)
    assert limited.get("/v2/users/me/watchlist", headers=a).status_code == 429
    assert limited.get("/v2/users/me/watchlist", headers=b).status_code == 401


def test_spoofed_forwarded_for_does_not_bypass(limited):
    # HF's proxy appends the real IP; the client controls everything to its left.
    codes = [
        limited.get(
            "/v2/users/me/watchlist",
            headers={"X-Forwarded-For": f"10.0.0.{i}, 203.0.113.9"},
        ).status_code
        for i in range(7)
    ]
    assert codes[-1] == 429


@pytest.mark.parametrize(
    "xff,hops,expected",
    [
        (None, 1, "testclient"),
        ("203.0.113.9", 1, "203.0.113.9"),
        ("1.1.1.1, 203.0.113.9", 1, "203.0.113.9"),
        ("1.1.1.1, 203.0.113.9, 10.0.0.2", 2, "203.0.113.9"),
        ("203.0.113.9", 2, "testclient"),  # fewer hops than configured -> socket peer
        ("1.1.1.1", 0, "testclient"),
    ],
)
def test_client_ip_resolution(xff, hops, expected):
    headers = [(b"x-forwarded-for", xff.encode())] if xff else []
    scope = {"type": "http", "headers": headers, "client": ("testclient", 50000)}
    assert client_ip(scope, hops) == expected


# ---------------------------------------------------------------- SSE streaming


def _why_ticket():
    return Ticket(
        user_id=USER_ID,
        prompts={
            "model": "gpt-test",
            "prompt_hash": "test",
            "created_at": 0,
            "calls": [{"call_id": 1, "messages": [{"role": "user", "content": "x"}]}],
        },
        meta={},
    )


def test_why_stream_passes_through_middleware(limited):
    app = limited.app
    app.state.ticket_store.tickets["sess_1"] = _why_ticket()
    app.state.fake_llm = FakeLLM(
        [json.dumps({"media_id": 603, "why": "Because."}),
         json.dumps({"media_id": 604, "why": "Also."})]
    )
    with limited.stream(
        "GET", "/discovery/explore/why", params={"query_id": "sess_1"}, headers=AUTH
    ) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        events = [line for line in resp.iter_lines() if line.startswith("event:")]
    assert events == [
        "event: started", "event: why_delta", "event: why_delta", "event: done"
    ]


def test_why_stream_other_users_ticket_forbidden(client):
    t = _why_ticket()
    t.user_id = "someone-else"
    client.app.state.ticket_store.tickets["sess_2"] = t
    resp = client.get("/discovery/explore/why", params={"query_id": "sess_2"}, headers=AUTH)
    assert resp.status_code == 403


# ---------------------------------------------------------------- error bodies


def test_unhandled_exception_is_generic(make_app):
    app = make_app(SecurityConfig(rate_limit_enabled=False))

    @app.get("/__boom")
    def boom():
        raise RuntimeError("db password=hunter2 at /workspace/app/x.py")

    resp = TestClient(app, raise_server_exceptions=False).get("/__boom")
    assert resp.status_code == 500
    body = resp.json()
    assert set(body) == {"detail", "error_id"}
    assert "hunter2" not in resp.text and "RuntimeError" not in resp.text


def test_http_500_detail_is_scrubbed(make_app):
    app = make_app(SecurityConfig(rate_limit_enabled=False))

    @app.get("/__boom500")
    def boom():
        raise HTTPException(500, "Supabase init failed: connection to 10.1.2.3 refused")

    resp = TestClient(app).get("/__boom500")
    assert resp.status_code == 500
    assert "10.1.2.3" not in resp.text


def test_corrupt_ticket_returns_generic_500(client):
    client.app.state.ticket_store.tickets["sess_3"] = Ticket(
        user_id=USER_ID, prompts={"not": "an envelope"}, meta={}
    )
    resp = client.get("/discovery/explore/why", params={"query_id": "sess_3"}, headers=AUTH)
    assert resp.status_code == 500
    assert "validation" not in resp.text.lower()
    assert "model" not in resp.text  # pydantic field name from the envelope


def test_4xx_details_kept(client):
    # Non-5xx HTTPException details are intentional, user-facing, and unchanged.
    resp = client.get("/discovery/explore/why", params={"query_id": "missing"}, headers=AUTH)
    assert resp.status_code == 404
    assert resp.json() == {"detail": "Unknown or expired query"}
