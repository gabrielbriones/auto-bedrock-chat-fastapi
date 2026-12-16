"""Tests for the Admin Token Usage Analytics HTTP routes.

Covers:

  (a) each of the four routes (``/summary``, ``/by-user``, ``/by-day``,
      ``/top-users``) returns the expected response envelope shape;
  (b) ``/by-day`` with an invalid range (``end <= start``) returns 400 with
      the ``invalid_date_range`` error code;
  (c) an unauthenticated request returns 401, and a non-admin request
      returns 403 (via ``require_admin`` raising ``AdminAPIError``, mirroring
      ``test_admin_openapi.py``'s pattern);
  (d) ``AutoLangChatPlugin._setup_admin_routes()`` does not register any
      ``/tokens/*`` route when ``_token_usage_store`` is ``None``, and does
      register all four when it is configured;
  (e) every route surfaces ``cache_read_tokens``/``cache_write_tokens``,
      defaulting to 0 when a store row omits them.

(a)-(c) use the lightweight ``load_module``-based import pattern (mirroring
``tests/test_admin_feedback_routes.py``) so these tests don't require the
heavy ``autolangchat`` package to be importable. (d) needs the real
``autolangchat.plugin`` module (and its ``langchain``/``langchain-aws``
dependencies), matching ``tests/test_plugin_lifecycle.py``'s approach.
"""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ._autolangchat_imports import load_module

exceptions_mod = load_module("autolangchat.exceptions", "exceptions.py")
models_mod = load_module("autolangchat.models", "models.py")
admin_errors_mod = load_module(
    "autolangchat.admin.admin_errors",
    "admin/admin_errors.py",
    extra_modules={"autolangchat.exceptions": exceptions_mod, "autolangchat.models": models_mod},
)
token_routes_mod = load_module(
    "autolangchat.admin.admin_token_routes",
    "admin/admin_token_routes.py",
    extra_modules={
        "autolangchat.exceptions": exceptions_mod,
        "autolangchat.models": models_mod,
        "autolangchat.admin.admin_errors": admin_errors_mod,
    },
)

AdminAPIError = exceptions_mod.AdminAPIError
register_admin_error_handlers = admin_errors_mod.register_admin_error_handlers
register_admin_token_routes = token_routes_mod.register_admin_token_routes


class _Identity(SimpleNamespace):
    user_id: str = "admin"


class _FakeTokenUsageStore:
    """In-memory stand-in for ``BaseTokenUsageStore`` — only the four
    read-only query methods the routes call are implemented."""

    def __init__(self):
        self.summary = [
            {
                "provider_id": "bedrock",
                "model_id": "m1",
                "input_tokens": 10,
                "output_tokens": 20,
                "cache_read_tokens": 6,
                "cache_write_tokens": 2,
                "turn_count": 2,
                "estimated_cost_micros": 1_250,
                "unpriced_turn_count": 1,
                "currency": "USD",
            }
        ]
        self.by_user = [
            {
                "session_id": "sess-1",
                "provider_id": "bedrock",
                "model_id": "m1",
                "input_tokens": 5,
                "output_tokens": 5,
                "cache_read_tokens": 3,
                "cache_write_tokens": 1,
                "turn_ts": "2026-01-15T00:00:00+00:00",
                "turn_id": "turn-1",
                "estimated_cost_micros": 625,
                "currency": "USD",
                "pricing_revision": "rev-1",
                "final": False,
            }
        ]
        self.by_day = [
            {
                "date": "2026-01-15",
                "input_tokens": 5,
                "output_tokens": 5,
                "cache_read_tokens": 3,
                "cache_write_tokens": 1,
                "turn_count": 1,
                "estimated_cost_micros": None,
                "unpriced_turn_count": 1,
                "currency": None,
            }
        ]
        self.top_users = [
            {
                "user_id": "alice",
                "input_tokens": 100,
                "output_tokens": 200,
                "cache_read_tokens": 40,
                "cache_write_tokens": 10,
                "estimated_cost_micros": 9_000,
                "unpriced_turn_count": 0,
                "currency": "USD",
            }
        ]
        self.list_by_user_calls = []
        self.aggregate_by_day_calls = []
        self.aggregate_by_user_calls = []
        self.by_provider = [
            {
                "provider_id": "bedrock",
                "input_tokens": 10,
                "output_tokens": 20,
                "turn_count": 2,
                "estimated_cost_micros": 1_250,
                "unpriced_turn_count": 0,
                "currency": "USD",
            },
            {
                "provider_id": "removed",
                "input_tokens": 1,
                "output_tokens": 2,
                "turn_count": 1,
                "estimated_cost_micros": None,
                "unpriced_turn_count": 1,
                "currency": None,
            },
        ]
        self.provider_filters = []

    async def aggregate_by_model(self, provider_id=None):
        self.provider_filters.append(("summary", provider_id))
        return self.summary

    async def aggregate_by_provider(self):
        return self.by_provider

    async def list_by_user(self, user_id, limit=50, offset=0, provider_id=None):
        self.list_by_user_calls.append((user_id, limit, offset))
        self.provider_filters.append(("by-user", provider_id))
        return self.by_user

    async def aggregate_by_day(self, start, end, provider_id=None):
        self.aggregate_by_day_calls.append((start, end))
        self.provider_filters.append(("by-day", provider_id))
        if end <= start:
            raise ValueError("end must be after start")
        return self.by_day

    async def aggregate_by_user(self, limit=10, provider_id=None):
        self.aggregate_by_user_calls.append(limit)
        self.provider_filters.append(("top-users", provider_id))
        return self.top_users[:limit]


def _build_app(store=None, *, require_admin=None):
    app = FastAPI()
    register_admin_error_handlers(app)

    if require_admin is None:

        async def require_admin():
            return _Identity(user_id="admin")

    register_admin_token_routes(
        app,
        prefix="/bedrock-chat/admin",
        token_usage_store=store or _FakeTokenUsageStore(),
        require_admin=require_admin,
    )
    return TestClient(app)


# ---------------------------------------------------------------------------
# Route-shape tests
# ---------------------------------------------------------------------------


def _labelled(rows, label="Amazon Bedrock"):
    return [{**row, "provider_label": label} for row in rows]


def test_tokens_summary_returns_expected_shape():
    client = _build_app()
    resp = client.get("/bedrock-chat/admin/tokens/summary")
    assert resp.status_code == 200
    assert resp.json() == {"items": _labelled(_FakeTokenUsageStore().summary)}


def test_tokens_by_user_returns_expected_shape():
    store = _FakeTokenUsageStore()
    client = _build_app(store)
    resp = client.get("/bedrock-chat/admin/tokens/by-user", params={"user_id": "alice"})
    assert resp.status_code == 200
    assert resp.json() == {
        "user_id": "alice",
        "items": _labelled(_FakeTokenUsageStore().by_user),
    }
    assert store.list_by_user_calls == [("alice", 50, 0)]


def test_tokens_by_provider_resolves_labels_and_keeps_removed_provider_ids():
    client = _build_app()

    resp = client.get("/bedrock-chat/admin/tokens/by-provider")

    assert resp.status_code == 200
    items = resp.json()["items"]
    assert [(i["provider_id"], i["provider_label"]) for i in items] == [
        ("bedrock", "Amazon Bedrock"),
        ("removed", "removed"),
    ]
    assert items[1]["estimated_cost_micros"] is None


def test_removed_provider_rows_render_in_every_route():
    store = _FakeTokenUsageStore()
    store.summary[0]["provider_id"] = "removed"
    store.by_user[0]["provider_id"] = "removed"
    client = _build_app(store)

    (summary,) = client.get("/bedrock-chat/admin/tokens/summary").json()["items"]
    (turn,) = client.get("/bedrock-chat/admin/tokens/by-user", params={"user_id": "alice"}).json()["items"]

    assert (summary["provider_id"], summary["provider_label"]) == ("removed", "removed")
    assert (turn["provider_id"], turn["provider_label"]) == ("removed", "removed")


def test_provider_id_filter_is_forwarded_by_every_route():
    store = _FakeTokenUsageStore()
    client = _build_app(store)
    day = {"start": "2026-01-01T00:00:00Z", "end": "2026-01-31T00:00:00Z"}

    client.get("/bedrock-chat/admin/tokens/summary", params={"provider_id": "openai"})
    client.get("/bedrock-chat/admin/tokens/by-user", params={"user_id": "alice", "provider_id": "openai"})
    client.get("/bedrock-chat/admin/tokens/by-day", params={**day, "provider_id": "openai"})
    client.get("/bedrock-chat/admin/tokens/top-users", params={"provider_id": "openai"})
    client.get("/bedrock-chat/admin/tokens/summary")

    assert store.provider_filters == [
        ("summary", "openai"),
        ("by-user", "openai"),
        ("by-day", "openai"),
        ("top-users", "openai"),
        ("summary", None),
    ]


def test_tokens_by_user_requires_user_id_query_param():
    client = _build_app()
    resp = client.get("/bedrock-chat/admin/tokens/by-user")
    assert resp.status_code == 422


def test_tokens_by_user_forwards_limit_and_offset():
    store = _FakeTokenUsageStore()
    client = _build_app(store)
    resp = client.get(
        "/bedrock-chat/admin/tokens/by-user",
        params={"user_id": "alice", "limit": 10, "offset": 5},
    )
    assert resp.status_code == 200
    assert store.list_by_user_calls == [("alice", 10, 5)]


def test_tokens_by_day_returns_expected_shape():
    client = _build_app()
    resp = client.get(
        "/bedrock-chat/admin/tokens/by-day",
        params={"start": "2026-01-01T00:00:00Z", "end": "2026-01-31T00:00:00Z"},
    )
    assert resp.status_code == 200
    assert resp.json() == {"items": _FakeTokenUsageStore().by_day}


def test_tokens_by_day_invalid_range_returns_400():
    client = _build_app()
    resp = client.get(
        "/bedrock-chat/admin/tokens/by-day",
        params={"start": "2026-01-31T00:00:00Z", "end": "2026-01-01T00:00:00Z"},
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "invalid_date_range"


def test_tokens_by_day_mixed_naive_and_aware_bounds_does_not_500():
    """A naive start/end (no UTC offset) mixed with a tz-aware one must not
    raise TypeError when compared — that would surface as an unintended 500
    instead of a clean 400/200. Naive input is treated as already-UTC."""
    client = _build_app()

    # Valid range once both are treated as UTC: naive start < aware end.
    resp = client.get(
        "/bedrock-chat/admin/tokens/by-day",
        params={"start": "2026-01-01T00:00:00", "end": "2026-01-31T00:00:00Z"},
    )
    assert resp.status_code == 200

    # Invalid range once both are treated as UTC: naive start > aware end.
    resp = client.get(
        "/bedrock-chat/admin/tokens/by-day",
        params={"start": "2026-01-31T00:00:00", "end": "2026-01-01T00:00:00Z"},
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid_date_range"


def test_tokens_by_day_requires_start_and_end():
    client = _build_app()
    resp = client.get("/bedrock-chat/admin/tokens/by-day")
    assert resp.status_code == 422


def test_tokens_top_users_returns_expected_shape():
    store = _FakeTokenUsageStore()
    client = _build_app(store)
    resp = client.get("/bedrock-chat/admin/tokens/top-users", params={"limit": 5})
    assert resp.status_code == 200
    assert resp.json() == {"items": _FakeTokenUsageStore().top_users}
    assert store.aggregate_by_user_calls == [5]


def test_tokens_top_users_uses_default_limit_when_omitted():
    store = _FakeTokenUsageStore()
    client = _build_app(store)
    resp = client.get("/bedrock-chat/admin/tokens/top-users")
    assert resp.status_code == 200
    assert store.aggregate_by_user_calls == [10]


def test_cache_token_fields_default_to_zero_when_store_rows_omit_them():
    """Rows from stores/fakes that predate the cache-token columns must still
    validate, reporting 0 for both counters."""
    store = _FakeTokenUsageStore()
    for rows in (store.summary, store.by_user, store.by_day, store.top_users):
        for row in rows:
            row.pop("cache_read_tokens")
            row.pop("cache_write_tokens")
    client = _build_app(store)

    responses = [
        client.get("/bedrock-chat/admin/tokens/summary"),
        client.get("/bedrock-chat/admin/tokens/by-user", params={"user_id": "alice"}),
        client.get(
            "/bedrock-chat/admin/tokens/by-day",
            params={"start": "2026-01-01T00:00:00Z", "end": "2026-01-31T00:00:00Z"},
        ),
        client.get("/bedrock-chat/admin/tokens/top-users"),
    ]

    for resp in responses:
        assert resp.status_code == 200
        (item,) = resp.json()["items"]
        assert item["cache_read_tokens"] == 0
        assert item["cache_write_tokens"] == 0


def test_cost_fields_default_when_store_rows_omit_them():
    """Rows from stores/fakes that predate the cost columns must still validate."""
    store = _FakeTokenUsageStore()
    for rows in (store.summary, store.by_user, store.by_day, store.top_users):
        for row in rows:
            for key in ("turn_id", "estimated_cost_micros", "currency", "pricing_revision", "final"):
                row.pop(key, None)
            row.pop("unpriced_turn_count", None)
    client = _build_app(store)

    (summary,) = client.get("/bedrock-chat/admin/tokens/summary").json()["items"]
    (turn,) = client.get("/bedrock-chat/admin/tokens/by-user", params={"user_id": "alice"}).json()["items"]

    assert (summary["estimated_cost_micros"], summary["unpriced_turn_count"]) == (None, 0)
    assert (turn["turn_id"], turn["estimated_cost_micros"], turn["currency"], turn["final"]) == (
        None,
        None,
        None,
        True,
    )


def test_openapi_documents_cache_token_fields():
    client = _build_app()
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    for name in ("TokenSummaryItem", "TokenByUserItem", "TokenByDayItem", "TokenTopUserItem"):
        props = schemas[name]["properties"]
        for field in ("cache_read_tokens", "cache_write_tokens"):
            assert props[field]["type"] == "integer"
            assert props[field]["minimum"] == 0
            assert props[field]["default"] == 0


# ---------------------------------------------------------------------------
# Auth tests
# ---------------------------------------------------------------------------


_ALL_TOKEN_ROUTES = (
    "/bedrock-chat/admin/tokens/summary",
    "/bedrock-chat/admin/tokens/by-provider",
    "/bedrock-chat/admin/tokens/by-user?user_id=u1",
    "/bedrock-chat/admin/tokens/by-day?start=2026-01-01T00:00:00Z&end=2026-01-02T00:00:00Z",
    "/bedrock-chat/admin/tokens/top-users",
)


@pytest.mark.parametrize("path", _ALL_TOKEN_ROUTES)
def test_unauthenticated_request_returns_401(path):
    async def require_admin():
        raise AdminAPIError(status_code=401, code="not_authenticated", detail="not authenticated")

    client = _build_app(require_admin=require_admin)
    resp = client.get(path)
    assert resp.status_code == 401
    assert resp.json()["code"] == "not_authenticated"


@pytest.mark.parametrize("path", _ALL_TOKEN_ROUTES)
def test_non_admin_request_returns_403(path):
    async def require_admin():
        raise AdminAPIError(status_code=403, code="not_admin", detail="not admin")

    client = _build_app(require_admin=require_admin)
    resp = client.get(path)
    assert resp.status_code == 403
    assert resp.json()["code"] == "not_admin"


# ---------------------------------------------------------------------------
# Plugin-level registration guard (requires the real ``autolangchat.plugin``
# module — mirrors ``tests/test_plugin_lifecycle.py``'s bare-plugin pattern).
# ---------------------------------------------------------------------------


def _make_config():
    return SimpleNamespace(
        chat_endpoint="/chat",
        admin_enabled=True,
        admin_verification_endpoint=None,
        admin_authorized_users=[],
        admin_allow_anonymous=False,
        sso_enabled=False,
        sso_session_secret=None,
        auth_verification_endpoint=None,
        supported_auth_types=[],
        require_tool_auth=False,
        enable_ui=False,
        kb_embedding_model="m",
        feedback_synthesis_system_prompt=None,
        timeout=30.0,
    )


def _make_bare_plugin(token_usage_store):
    from autolangchat.admin.admin_auth import build_admin_authorizer
    from autolangchat.plugin import AutoLangChatPlugin

    plugin = object.__new__(AutoLangChatPlugin)
    plugin.app = FastAPI()
    plugin.app_base_url = "http://localhost:8000"
    plugin.config = _make_config()
    plugin.sso_session_store = None
    plugin.embedding_client = None
    plugin._feedback_store = None
    plugin._kb_store = None
    plugin._admin_authorizer_override = None
    plugin._token_usage_store = token_usage_store
    plugin._admin_authorizer = build_admin_authorizer(plugin.config, app_base_url=plugin.app_base_url)
    plugin._setup_admin_routes()
    return plugin


def _route_paths(app: FastAPI) -> list:
    """Return every registered route path via the OpenAPI schema.

    Deliberately avoids introspecting ``app.routes`` directly — FastAPI's
    internal representation of included routers has changed across
    versions (e.g. 0.139 wraps included routers in a
    ``fastapi.routing._IncludedRouter`` that doesn't expose ``.path``
    directly), while ``/openapi.json`` is a stable public contract.
    Mirrors the approach already used by ``test_admin_openapi.py``.
    """
    schema = TestClient(app).get("/openapi.json").json()
    return list(schema["paths"].keys())


def test_routes_not_registered_when_store_is_none():
    plugin = _make_bare_plugin(None)
    paths = _route_paths(plugin.app)
    assert not any("/tokens/" in p for p in paths)


def test_routes_registered_when_store_is_configured():
    plugin = _make_bare_plugin(_FakeTokenUsageStore())
    paths = sorted(p for p in _route_paths(plugin.app) if "/tokens/" in p)
    assert paths == [
        "/chat/admin/tokens/by-day",
        "/chat/admin/tokens/by-provider",
        "/chat/admin/tokens/by-user",
        "/chat/admin/tokens/summary",
        "/chat/admin/tokens/top-users",
    ]
