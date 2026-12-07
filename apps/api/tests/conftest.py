"""Test harness: the real app (routers, middleware, handlers) without its lifespan.

The lifespan would connect to Qdrant/Redis/Supabase and load models, so instead we
populate ``app.state`` with fakes and stub the one network call auth makes
(Supabase GoTrue ``auth.get_user``). Everything between the socket and the route
handlers (CORS, rate limiting, auth dependencies, validation, error handlers)
is the production code path.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("REELIX_SKIP_RECOMMENDER_INIT", "1")

import pytest
from fastapi.testclient import TestClient

import app.deps.supabase_client as sbc
from app.deps.deps_llm import get_chat_completion_llm
from app.main import create_app
from app.security import SecurityConfig

VALID_TOKEN = "valid-test-token"
USER_ID = "00000000-0000-4000-8000-000000000001"
AUTH = {"Authorization": f"Bearer {VALID_TOKEN}"}
BAD_AUTH = {"Authorization": "Bearer not-a-real-token"}


class FakeQuery:
    """Chainable PostgREST query builder stand-in: every call returns itself."""

    def __getattr__(self, name):
        return self

    def __call__(self, *args, **kwargs):
        return self

    def execute(self):
        return SimpleNamespace(data=[], count=0)


class FakeAuth:
    def get_user(self, token):
        if token == VALID_TOKEN:
            return SimpleNamespace(user=SimpleNamespace(id=USER_ID))
        raise Exception("invalid JWT: unable to parse or verify signature")


class FakeSupabase:
    def __init__(self):
        self.auth = FakeAuth()
        self.postgrest = SimpleNamespace(auth=lambda token: None)

    def table(self, name):
        return FakeQuery()


class FakeTicketStore:
    def __init__(self):
        self.tickets: dict[str, object] = {}

    async def get(self, key):
        return self.tickets.get(key)

    async def touch(self, key, ttl_sec):
        return None

    async def put(self, key, ticket, ttl_sec=None):
        self.tickets[key] = ticket


@pytest.fixture(autouse=True)
def fake_supabase(monkeypatch):
    monkeypatch.setattr(sbc, "_create_client", lambda creds: FakeSupabase())


class FakeLLM:
    """Streams canned JSONL 'why' lines, like the explanation LLM does."""

    def __init__(self, lines: list[str] | None = None):
        self.lines = lines or []

    def chat_stream(self, **kwargs):
        async def gen():
            for line in self.lines:
                yield line + "\n"

        return gen()


def _build(security: SecurityConfig):
    app = create_app(security)
    app.state.settings = SimpleNamespace(
        app_name="test", supabase_url="http://supabase.invalid", supabase_api_key="anon"
    )
    # Placeholders so dependency resolution succeeds; no scanned request should
    # ever get far enough to call into them.
    for name in (
        "qdrant", "why_cache", "state_store", "agent_rec_runner", "recommend_pipeline",
        "tool_registry", "tool_runner", "logger",
    ):
        setattr(app.state, name, SimpleNamespace())
    app.state.recipes = {}
    app.state.ticket_store = FakeTicketStore()
    app.state.fake_llm = FakeLLM()
    app.dependency_overrides[get_chat_completion_llm] = lambda: app.state.fake_llm
    return app


@pytest.fixture
def make_app():
    return _build


@pytest.fixture
def app():
    # Rate limiting off so the payload matrix doesn't trip it; it has its own tests.
    return _build(SecurityConfig(enable_docs=False, rate_limit_enabled=False))


@pytest.fixture
def client(app):
    # raise_server_exceptions=False: assert on the HTTP response a real client
    # would see (a 500), instead of the exception propagating into the test.
    return TestClient(app, raise_server_exceptions=False)
