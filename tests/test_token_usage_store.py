"""Store-level unit tests for the token-usage backend.

Covers the SQLite ``TokenUsageStore``:

  (a) ``record_turn`` inserts a row that can be read back exactly;
  (b) a duplicate ``turn_id`` is silently ignored (idempotency) rather than
      raising or double-counting;
  (e) ``cache_read_tokens``/``cache_write_tokens`` are persisted (default 0),
      summed by the aggregate queries, and added to a pre-existing table
      that lacks them by the idempotent migration run on ``open()``.

And the Postgres ``TokenUsageStore`` (faked async connection layer, no live
server in CI, mirroring the ``test_feedback_store_delete`` approach):

  (c) ``record_turn`` inserts a row via ``INSERT ... ON CONFLICT DO NOTHING``;
  (d) a duplicate ``turn_id`` does not overwrite the existing row;
  (f) the cache-token columns round-trip through every query, and the
      schema DDL carries ``ADD COLUMN IF NOT EXISTS`` migrations for them.

Mirrors the ``load_module``-based import pattern used by
``tests/test_feedback_store_delete.py`` so these tests don't require the
heavy ``autolangchat`` package (and its ``langchain``/``langchain-aws``
dependencies) to be importable.
"""

import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from ._autolangchat_imports import install_package_stubs, load_module

token_usage_base_mod = load_module(
    "autolangchat.db.token_usage_base",
    "db/token_usage_base.py",
)
token_usage_sqlite_mod = load_module(
    "autolangchat.db.token_usage_sqlite",
    "db/token_usage_sqlite.py",
    extra_modules={
        "autolangchat.db.token_usage_base": token_usage_base_mod,
    },
)
token_usage_postgres_mod = load_module(
    "autolangchat.db.token_usage_postgres",
    "db/token_usage_postgres.py",
    extra_modules={
        "autolangchat.db.token_usage_base": token_usage_base_mod,
    },
)

SQLiteTokenUsageStore = token_usage_sqlite_mod.SQLiteTokenUsageStore
PostgresTokenUsageStore = token_usage_postgres_mod.PostgresTokenUsageStore

# Cost/final fields of a row written without a cost estimate.
_UNPRICED_TURN = {
    "estimated_cost_micros": None,
    "currency": None,
    "pricing_revision": None,
    "final": True,
    "provider_id": "bedrock",
}


def _unpriced(count):
    """Cost fields of an aggregate over ``count`` unpriced turns."""
    return {"estimated_cost_micros": None, "unpriced_turn_count": count, "currency": None}


@pytest.fixture(autouse=True)
def _package_stubs():
    """Install lightweight ``autolangchat`` package stubs only while this
    module's tests run.

    The SQLite store resolves its schema DDL at runtime via
    ``importlib.resources.files("autolangchat.db.sql")``, which requires
    ``autolangchat.db`` to be importable. Installing path-only stubs lets
    that lookup resolve the lightweight ``autolangchat.db.sql`` subpackage
    without importing the heavy real ``autolangchat.db`` package.

    Scoping the stubs to test execution (rather than installing them at
    module import time) keeps them out of ``sys.modules`` during
    collection, so they cannot shadow the real package for other test
    modules collected later.
    """
    stubs = install_package_stubs()
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    try:
        yield
    finally:
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous


async def _open_sqlite_store():
    store = SQLiteTokenUsageStore(":memory:")
    await store.open()
    return store


def _select_all(store):
    return store._conn.execute(
        "SELECT id, session_id, user_id, model_id, input_tokens, output_tokens, turn_ts,"
        " cache_read_tokens, cache_write_tokens FROM token_usage"
    ).fetchall()


async def test_record_turn_inserts_a_row():
    store = await _open_sqlite_store()
    try:
        ts = datetime(2026, 7, 8, 12, 0, 0, tzinfo=timezone.utc)
        await store.record_turn(
            turn_id="turn-1",
            session_id="sess-1",
            user_id="alice",
            model_id="us.anthropic.claude-sonnet-4-6",
            input_tokens=120,
            output_tokens=240,
            turn_ts=ts,
        )

        rows = _select_all(store)
        assert rows == [
            (
                "turn-1",
                "sess-1",
                "alice",
                "us.anthropic.claude-sonnet-4-6",
                120,
                240,
                "2026-07-08T12:00:00+00:00",
                0,
                0,
            )
        ]
    finally:
        await store.close()


async def test_record_turn_persists_cache_token_counts():
    store = await _open_sqlite_store()
    try:
        await store.record_turn(
            turn_id="turn-1",
            session_id="sess-1",
            user_id="alice",
            model_id="model-a",
            input_tokens=1000,
            output_tokens=50,
            turn_ts=datetime(2026, 7, 8, tzinfo=timezone.utc),
            cache_read_tokens=800,
            cache_write_tokens=150,
        )

        rows = _select_all(store)
        assert rows[0][7:] == (800, 150)
    finally:
        await store.close()


async def test_record_turn_allows_null_user_id():
    """``user_id`` is optional (anonymous sessions have none)."""
    store = await _open_sqlite_store()
    try:
        await store.record_turn(
            turn_id="turn-anon",
            session_id="sess-1",
            user_id=None,
            model_id="us.anthropic.claude-sonnet-4-6",
            input_tokens=10,
            output_tokens=20,
            turn_ts=datetime.now(timezone.utc),
        )

        rows = _select_all(store)
        assert len(rows) == 1
        assert rows[0][2] is None
    finally:
        await store.close()


async def test_duplicate_turn_id_is_silently_ignored():
    store = await _open_sqlite_store()
    try:
        ts = datetime.now(timezone.utc)
        await store.record_turn(
            turn_id="turn-1",
            session_id="sess-1",
            user_id="alice",
            model_id="model-a",
            input_tokens=10,
            output_tokens=20,
            turn_ts=ts,
            cache_read_tokens=4,
            cache_write_tokens=2,
        )
        # Same turn_id, different (bogus) counts — must be ignored, not
        # overwritten and not raise a duplicate-key error.
        await store.record_turn(
            turn_id="turn-1",
            session_id="sess-1",
            user_id="alice",
            model_id="model-a",
            input_tokens=999,
            output_tokens=999,
            turn_ts=ts,
            cache_read_tokens=999,
            cache_write_tokens=999,
        )

        rows = _select_all(store)
        assert len(rows) == 1
        assert rows[0][4] == 10
        assert rows[0][5] == 20
        assert rows[0][7:] == (4, 2)
    finally:
        await store.close()


# ---------------------------------------------------------------------------
# SQLite store — cache-token column migration
# ---------------------------------------------------------------------------

# ``token_usage`` DDL as shipped before the cache-token columns existed.
_LEGACY_SQLITE_DDL = """
    CREATE TABLE token_usage (
        id            TEXT PRIMARY KEY,
        session_id    TEXT NOT NULL,
        user_id       TEXT,
        model_id      TEXT NOT NULL,
        input_tokens  INTEGER NOT NULL CHECK (input_tokens >= 0),
        output_tokens INTEGER NOT NULL CHECK (output_tokens >= 0),
        turn_ts       TEXT NOT NULL
    );
    INSERT INTO token_usage VALUES
        ('legacy-1', 'sess-old', 'alice', 'model-a', 70, 30, '2026-06-30T08:00:00+00:00');
"""


def _columns(conn):
    return [row[1] for row in conn.execute("PRAGMA table_info(token_usage)")]


async def _open_legacy_sqlite_store(monkeypatch, init_schema=True):
    """Open a store whose ``sqlite3.connect`` returns an in-memory DB that
    already holds a legacy ``token_usage`` table (no cache-token columns)."""
    legacy_conn = sqlite3.connect(":memory:", check_same_thread=False)
    legacy_conn.executescript(_LEGACY_SQLITE_DDL)
    legacy_conn.commit()
    monkeypatch.setattr(token_usage_sqlite_mod.sqlite3, "connect", lambda *args, **kwargs: legacy_conn)
    store = SQLiteTokenUsageStore(":memory:", init_schema=init_schema)
    await store.open()
    return store


@pytest.mark.parametrize("init_schema", [True, False])
async def test_open_migrates_legacy_table_missing_cache_columns(monkeypatch, init_schema):
    store = await _open_legacy_sqlite_store(monkeypatch, init_schema=init_schema)
    try:
        assert {"cache_read_tokens", "cache_write_tokens"} <= set(_columns(store._conn))
        # Pre-existing rows pick up the column default.
        assert _select_all(store) == [
            ("legacy-1", "sess-old", "alice", "model-a", 70, 30, "2026-06-30T08:00:00+00:00", 0, 0)
        ]

        await store.record_turn(
            "t-new",
            "sess-new",
            "alice",
            "model-a",
            100,
            10,
            datetime(2026, 7, 1, tzinfo=timezone.utc),
            cache_read_tokens=60,
            cache_write_tokens=20,
        )

        assert await store.aggregate_by_model() == [
            {
                "provider_id": "bedrock",
                "model_id": "model-a",
                "input_tokens": 170,
                "output_tokens": 40,
                "cache_read_tokens": 60,
                "cache_write_tokens": 20,
                "turn_count": 2,
                **_unpriced(2),
            }
        ]
        rows = await store.list_by_user("alice")
        assert [(r["cache_read_tokens"], r["cache_write_tokens"]) for r in rows] == [(60, 20), (0, 0)]
    finally:
        await store.close()


async def test_column_migration_is_idempotent(monkeypatch):
    store = await _open_legacy_sqlite_store(monkeypatch)
    try:
        before = _columns(store._conn)
        # Re-running against an already-migrated table must be a no-op
        # rather than raising "duplicate column name".
        SQLiteTokenUsageStore._migrate_columns_locked(store._conn)
        assert _columns(store._conn) == before
        assert before.count("cache_read_tokens") == 1
        assert before.count("cache_write_tokens") == 1
    finally:
        await store.close()


async def test_column_migration_skips_missing_table():
    """``init_schema=False`` on a fresh DB: no table yet, nothing to migrate."""
    store = SQLiteTokenUsageStore(":memory:", init_schema=False)
    await store.open()
    try:
        assert _columns(store._conn) == []
    finally:
        await store.close()


async def test_open_migrates_legacy_table_with_cost_and_final_columns(monkeypatch):
    store = await _open_legacy_sqlite_store(monkeypatch)
    try:
        assert {"estimated_cost_micros", "currency", "pricing_revision", "final"} <= set(_columns(store._conn))
        (legacy,) = await store.list_by_user("alice")
        # Rows written before the column existed were complete when written.
        assert legacy["final"] is True
        assert legacy["estimated_cost_micros"] is None
    finally:
        await store.close()


# ---------------------------------------------------------------------------
# SQLite store — upsert and events
# ---------------------------------------------------------------------------


async def _record_pending_then(store, **final_overrides):
    ts = datetime(2026, 7, 1, tzinfo=timezone.utc)
    await store.record_turn(
        "t1", "sess-1", "alice", "model-a", 100, 10, ts, estimated_cost_micros=500, currency="USD", final=False
    )
    kwargs = {"input_tokens": 130, "output_tokens": 14, "estimated_cost_micros": 600, "final": True}
    kwargs.update(final_overrides)
    await store.record_turn("t1", "sess-1", "alice", "model-a", turn_ts=ts, currency="USD", **kwargs)


async def test_record_turn_upserts_pending_row_with_final_totals():
    store = await _open_sqlite_store()
    try:
        await _record_pending_then(store)

        (row,) = await store.list_by_user("alice")
        assert (row["input_tokens"], row["output_tokens"], row["estimated_cost_micros"], row["final"]) == (
            130,
            14,
            600,
            True,
        )
        assert row["turn_ts"] == "2026-07-01T00:00:00+00:00"
    finally:
        await store.close()


async def test_record_turn_never_overwrites_a_final_row():
    store = await _open_sqlite_store()
    try:
        await _record_pending_then(store)
        # A queued retry of the earlier pending write replays after the final one.
        await store.record_turn(
            "t1",
            "sess-1",
            "alice",
            "model-a",
            100,
            10,
            datetime(2026, 7, 1, tzinfo=timezone.utc),
            estimated_cost_micros=500,
            final=False,
        )

        (row,) = await store.list_by_user("alice")
        assert (row["input_tokens"], row["estimated_cost_micros"], row["final"]) == (130, 600, True)
    finally:
        await store.close()


def _event(event_id, turn_id="t1", purpose="chat", provider_id="bedrock"):
    return SimpleNamespace(
        event_id=event_id,
        turn_id=turn_id,
        purpose=purpose,
        model_family="anthropic",
        model_id="model-a",
        provider_id=provider_id,
        input_tokens=10,
        output_tokens=2,
        cache_read_tokens=3,
        cache_write_tokens=1,
        cache_write_1h_tokens=1,
        ts=datetime(2026, 7, 1, tzinfo=timezone.utc),
    )


async def test_record_events_is_idempotent_on_event_id():
    store = await _open_sqlite_store()
    try:
        await store.record_events([_event("e1"), _event("e2", purpose="title")])
        await store.record_events([_event("e1"), _event("e2", purpose="title")])

        rows = store._conn.execute(
            "SELECT id, turn_id, purpose, input_tokens, cache_read_tokens, cache_write_1h_tokens, event_ts "
            "FROM token_usage_events ORDER BY id"
        ).fetchall()
        assert rows == [
            ("e1", "t1", "chat", 10, 3, 1, "2026-07-01T00:00:00+00:00"),
            ("e2", "t1", "title", 10, 3, 1, "2026-07-01T00:00:00+00:00"),
        ]
    finally:
        await store.close()


_LEGACY_EVENTS_DDL = """
    CREATE TABLE token_usage_events (
        id                    TEXT PRIMARY KEY,
        turn_id               TEXT NOT NULL,
        purpose               TEXT NOT NULL,
        provider              TEXT NOT NULL,
        model_id              TEXT NOT NULL,
        input_tokens          INTEGER NOT NULL CHECK (input_tokens >= 0),
        output_tokens         INTEGER NOT NULL CHECK (output_tokens >= 0),
        cache_read_tokens     INTEGER NOT NULL DEFAULT 0 CHECK (cache_read_tokens >= 0),
        cache_write_tokens    INTEGER NOT NULL DEFAULT 0 CHECK (cache_write_tokens >= 0),
        cache_write_1h_tokens INTEGER NOT NULL DEFAULT 0 CHECK (cache_write_1h_tokens >= 0),
        event_ts              TEXT NOT NULL
    );
    INSERT INTO token_usage_events VALUES
        ('legacy-e1', 't0', 'chat', 'anthropic', 'model-a', 5, 1, 0, 0, 0, '2026-06-30T08:00:00+00:00');
"""


def _event_columns(conn):
    return [row[1] for row in conn.execute("PRAGMA table_info(token_usage_events)")]


@pytest.mark.parametrize("init_schema", [True, False])
async def test_open_renames_legacy_events_provider_column_keeping_rows(monkeypatch, init_schema):
    legacy_conn = sqlite3.connect(":memory:", check_same_thread=False)
    legacy_conn.executescript(_LEGACY_EVENTS_DDL)
    legacy_conn.commit()
    monkeypatch.setattr(token_usage_sqlite_mod.sqlite3, "connect", lambda *args, **kwargs: legacy_conn)
    store = SQLiteTokenUsageStore(":memory:", init_schema=init_schema)
    await store.open()
    try:
        columns = _event_columns(store._conn)
        assert "model_family" in columns and "provider" not in columns
        assert store._conn.execute("SELECT id, model_family FROM token_usage_events").fetchall() == [
            ("legacy-e1", "anthropic")
        ]

        await store.record_events([_event("e1")])
        assert store._conn.execute("SELECT model_family FROM token_usage_events WHERE id = 'e1'").fetchall() == [
            ("anthropic",)
        ]
    finally:
        await store.close()


async def test_events_column_rename_is_idempotent_and_fresh_db_uses_new_name():
    store = await _open_sqlite_store()
    try:
        before = _event_columns(store._conn)
        assert "model_family" in before and "provider" not in before

        SQLiteTokenUsageStore._rename_events_provider_column_locked(store._conn)

        assert _event_columns(store._conn) == before
    finally:
        await store.close()


async def test_events_column_rename_skips_missing_table():
    store = SQLiteTokenUsageStore(":memory:", init_schema=False)
    await store.open()
    try:
        assert _event_columns(store._conn) == []
    finally:
        await store.close()


async def test_aggregates_sum_priced_turns_and_count_unpriced_ones():
    store = await _open_sqlite_store()
    try:
        ts = datetime(2026, 7, 1, tzinfo=timezone.utc)
        await store.record_turn("t1", "s", "alice", "model-a", 1, 1, ts, estimated_cost_micros=250, currency="USD")
        await store.record_turn("t2", "s", "alice", "model-a", 1, 1, ts, estimated_cost_micros=750, currency="USD")
        await store.record_turn("t3", "s", "alice", "model-a", 1, 1, ts)

        (by_model,) = await store.aggregate_by_model()
        (by_user,) = await store.aggregate_by_user()

        assert (by_model["estimated_cost_micros"], by_model["unpriced_turn_count"]) == (1_000, 1)
        assert (by_user["estimated_cost_micros"], by_user["unpriced_turn_count"]) == (1_000, 1)
        assert (by_model["currency"], by_user["currency"]) == ("USD", "USD")
    finally:
        await store.close()


async def test_aggregates_do_not_sum_costs_across_currencies():
    store = await _open_sqlite_store()
    try:
        ts = datetime(2026, 7, 1, tzinfo=timezone.utc)
        await store.record_turn("t1", "s", "alice", "model-a", 1, 1, ts, estimated_cost_micros=250, currency="USD")
        await store.record_turn("t2", "s", "alice", "model-a", 1, 1, ts, estimated_cost_micros=750, currency="EUR")

        (by_model,) = await store.aggregate_by_model()
        (by_user,) = await store.aggregate_by_user()
        (by_day,) = await store.aggregate_by_day(ts - timedelta(days=1), ts + timedelta(days=1))

        for row in (by_model, by_user, by_day):
            assert (row["estimated_cost_micros"], row["currency"], row["unpriced_turn_count"]) == (None, None, 0)
    finally:
        await store.close()


# ---------------------------------------------------------------------------
# SQLite store — query methods
# ---------------------------------------------------------------------------


async def _seed(store):
    ts1 = datetime(2026, 7, 1, 10, 0, 0, tzinfo=timezone.utc)
    ts2 = datetime(2026, 7, 1, 14, 0, 0, tzinfo=timezone.utc)
    ts3 = datetime(2026, 7, 2, 9, 0, 0, tzinfo=timezone.utc)
    await store.record_turn("t1", "sess-1", "alice", "model-a", 10, 20, ts1, cache_read_tokens=4, cache_write_tokens=2)
    # No cache counts supplied — both default to 0.
    await store.record_turn("t2", "sess-1", "alice", "model-b", 5, 5, ts2)
    await store.record_turn(
        "t3", "sess-2", "bob", "model-a", 100, 200, ts3, cache_read_tokens=60, cache_write_tokens=30
    )
    return ts1, ts2, ts3


async def test_list_by_user_returns_rows_newest_first():
    store = await _open_sqlite_store()
    try:
        await _seed(store)
        rows = await store.list_by_user("alice")
        assert rows == [
            {
                "session_id": "sess-1",
                "model_id": "model-b",
                "input_tokens": 5,
                "output_tokens": 5,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "turn_ts": "2026-07-01T14:00:00+00:00",
                "turn_id": "t2",
                **_UNPRICED_TURN,
            },
            {
                "session_id": "sess-1",
                "model_id": "model-a",
                "input_tokens": 10,
                "output_tokens": 20,
                "cache_read_tokens": 4,
                "cache_write_tokens": 2,
                "turn_ts": "2026-07-01T10:00:00+00:00",
                "turn_id": "t1",
                **_UNPRICED_TURN,
            },
        ]
    finally:
        await store.close()


async def test_list_by_user_respects_limit_and_offset():
    store = await _open_sqlite_store()
    try:
        await _seed(store)
        first_page = await store.list_by_user("alice", limit=1, offset=0)
        second_page = await store.list_by_user("alice", limit=1, offset=1)
        assert len(first_page) == 1
        assert len(second_page) == 1
        assert first_page[0]["model_id"] == "model-b"
        assert second_page[0]["model_id"] == "model-a"
    finally:
        await store.close()


async def test_list_by_user_rejects_invalid_pagination():
    store = await _open_sqlite_store()
    try:
        with pytest.raises(ValueError):
            await store.list_by_user("alice", limit=0)
        with pytest.raises(ValueError):
            await store.list_by_user("alice", offset=-1)
    finally:
        await store.close()


async def test_list_by_user_returns_empty_for_unknown_user():
    store = await _open_sqlite_store()
    try:
        await _seed(store)
        assert await store.list_by_user("nobody") == []
    finally:
        await store.close()


async def test_aggregate_by_model_sums_and_counts_per_model():
    store = await _open_sqlite_store()
    try:
        await _seed(store)
        rows = await store.aggregate_by_model()
        assert rows == [
            {
                "provider_id": "bedrock",
                "model_id": "model-a",
                "input_tokens": 110,
                "output_tokens": 220,
                "cache_read_tokens": 64,
                "cache_write_tokens": 32,
                "turn_count": 2,
                **_unpriced(2),
            },
            {
                "provider_id": "bedrock",
                "model_id": "model-b",
                "input_tokens": 5,
                "output_tokens": 5,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "turn_count": 1,
                **_unpriced(1),
            },
        ]
    finally:
        await store.close()


async def test_aggregate_by_day_buckets_by_utc_date():
    store = await _open_sqlite_store()
    try:
        await _seed(store)
        rows = await store.aggregate_by_day(
            datetime(2026, 7, 1, tzinfo=timezone.utc),
            datetime(2026, 7, 3, tzinfo=timezone.utc),
        )
        assert rows == [
            {
                "date": "2026-07-01",
                "input_tokens": 15,
                "output_tokens": 25,
                "cache_read_tokens": 4,
                "cache_write_tokens": 2,
                "turn_count": 2,
                **_unpriced(2),
            },
            {
                "date": "2026-07-02",
                "input_tokens": 100,
                "output_tokens": 200,
                "cache_read_tokens": 60,
                "cache_write_tokens": 30,
                "turn_count": 1,
                **_unpriced(1),
            },
        ]
    finally:
        await store.close()


async def test_aggregate_by_day_excludes_rows_outside_range():
    store = await _open_sqlite_store()
    try:
        await _seed(store)
        rows = await store.aggregate_by_day(
            datetime(2026, 7, 1, tzinfo=timezone.utc),
            datetime(2026, 7, 2, tzinfo=timezone.utc),
        )
        assert rows == [
            {
                "date": "2026-07-01",
                "input_tokens": 15,
                "output_tokens": 25,
                "cache_read_tokens": 4,
                "cache_write_tokens": 2,
                "turn_count": 2,
                **_unpriced(2),
            }
        ]
    finally:
        await store.close()


async def test_aggregate_by_day_rejects_end_not_after_start():
    store = await _open_sqlite_store()
    try:
        ts = datetime(2026, 7, 1, tzinfo=timezone.utc)
        with pytest.raises(ValueError):
            await store.aggregate_by_day(ts, ts)
    finally:
        await store.close()


async def test_aggregate_by_user_ranks_by_combined_tokens_desc():
    store = await _open_sqlite_store()
    try:
        await _seed(store)
        # alice: 15 input + 25 output = 40 combined; bob: 100 + 200 = 300 combined.
        rows = await store.aggregate_by_user()
        assert rows == [
            {
                "user_id": "bob",
                "input_tokens": 100,
                "output_tokens": 200,
                "cache_read_tokens": 60,
                "cache_write_tokens": 30,
                **_unpriced(1),
            },
            {
                "user_id": "alice",
                "input_tokens": 15,
                "output_tokens": 25,
                "cache_read_tokens": 4,
                "cache_write_tokens": 2,
                **_unpriced(2),
            },
        ]
    finally:
        await store.close()


async def test_aggregate_by_user_respects_limit():
    store = await _open_sqlite_store()
    try:
        await _seed(store)
        rows = await store.aggregate_by_user(limit=1)
        assert rows == [
            {
                "user_id": "bob",
                "input_tokens": 100,
                "output_tokens": 200,
                "cache_read_tokens": 60,
                "cache_write_tokens": 30,
                **_unpriced(1),
            }
        ]
    finally:
        await store.close()


async def test_aggregate_by_user_breaks_ties_by_user_id_ascending():
    """When two users have the same combined token total, ordering must be
    deterministic (user_id ASC) rather than left to the DB engine's
    unspecified tie behavior."""
    store = await _open_sqlite_store()
    try:
        ts = datetime(2026, 7, 1, tzinfo=timezone.utc)
        await store.record_turn("t1", "sess-1", "carol", "model-a", 5, 5, ts)
        await store.record_turn("t2", "sess-2", "alice", "model-a", 5, 5, ts)
        await store.record_turn("t3", "sess-3", "bob", "model-a", 5, 5, ts)

        rows = await store.aggregate_by_user()

        assert [r["user_id"] for r in rows] == ["alice", "bob", "carol"]
    finally:
        await store.close()


async def test_aggregate_by_user_excludes_anonymous_rows():
    store = await _open_sqlite_store()
    try:
        await store.record_turn(
            "t-anon", "sess-3", None, "model-a", 500, 500, datetime(2026, 7, 3, tzinfo=timezone.utc)
        )
        await _seed(store)
        rows = await store.aggregate_by_user()
        assert all(r["user_id"] is not None for r in rows)
        assert {r["user_id"] for r in rows} == {"alice", "bob"}
    finally:
        await store.close()


async def test_aggregate_by_user_rejects_non_positive_limit():
    store = await _open_sqlite_store()
    try:
        with pytest.raises(ValueError):
            await store.aggregate_by_user(limit=0)
    finally:
        await store.close()


# ---------------------------------------------------------------------------
# Postgres store (faked async connection layer)
# ---------------------------------------------------------------------------


class _FakeCursor:
    """Async cursor faking enough Postgres semantics to exercise the store's
    SQL against an in-memory ``{turn_id: full_row_tuple}`` dict.

    ``full_row_tuple`` order matches the store's INSERT column list:
    ``(id, session_id, user_id, model_id, input_tokens, output_tokens, turn_ts,
    cache_read_tokens, cache_write_tokens, estimated_cost_micros, currency,
    pricing_revision, final, provider_id)``.

    Supports:

    * ``INSERT ... ON CONFLICT DO UPDATE ... WHERE NOT final`` — updates the
      counters/cost of a pending row only (mirrors real Postgres semantics).
    * ``INSERT INTO token_usage_events ... ON CONFLICT DO NOTHING``.
    * The four read-only queries used by ``list_by_user``,
      ``aggregate_by_model``, ``aggregate_by_day``, and ``aggregate_by_user``,
      distinguished by a short substring unique to each query in the store's
      SQL text (rather than a real SQL parser).
    """

    def __init__(self, rows, executed_ddl=None, events=None):
        self._rows = rows
        self._executed_ddl = executed_ddl if executed_ddl is not None else []
        self._events = events if events is not None else {}
        self._result = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def executemany(self, sql, rows):
        assert "INSERT INTO token_usage_events" in sql and "ON CONFLICT (id) DO NOTHING" in sql
        for row in rows:
            self._events.setdefault(row[0], tuple(row))

    async def execute(self, sql, params=()):
        if "CREATE TABLE IF NOT EXISTS token_usage" in sql:
            self._executed_ddl.append(sql)
            return

        if sql.startswith("UPDATE token_usage_events"):
            for key, event in list(self._events.items()):
                if event[5] is None:
                    self._events[key] = (*event[:5], params[0], *event[6:])
            return

        if sql.startswith("UPDATE token_usage "):
            for key, row in list(self._rows.items()):
                if row[13] is None:
                    self._rows[key] = (*row[:13], params[0])
            return

        if "INSERT INTO token_usage" in sql:
            turn_id = str(params[0])
            existing = self._rows.get(turn_id)
            if existing is None:
                self._rows[turn_id] = tuple(params)
            elif not existing[12]:
                self._rows[turn_id] = (*existing[:4], *params[4:6], existing[6], *params[7:13], existing[13])
            return

        values = list(self._rows.values())

        def _cost(rows):
            priced = [v[9] for v in rows if v[9] is not None]
            currencies = {v[10] for v in rows if v[10] is not None}
            shared = next(iter(currencies)) if len(currencies) == 1 else None
            return [sum(priced) if priced and shared else None, len(rows) - len(priced), shared]

        if "WHERE user_id = %s" in sql:
            user_id, *provider, limit, offset = params
            matched = [v for v in values if v[2] == user_id and (not provider or v[13] == provider[0])]
            # Emulate ORDER BY turn_ts DESC, id ASC: sort by the ascending
            # secondary key first, then stable-sort by the descending
            # primary key so ties on turn_ts keep id ascending (Python's
            # sort is stable, so the first sort's order is preserved for
            # ties in the second).
            matched.sort(key=lambda v: v[0])
            matched.sort(key=lambda v: v[6], reverse=True)
            page = matched[offset : offset + limit]
            self._result = [
                (v[1], v[3], v[4], v[5], v[7], v[8], v[6], v[0], v[9], v[10], v[11], v[12], v[13]) for v in page
            ]
            return

        if "GROUP BY provider_id, model_id" in sql:
            by_model = {}
            for v in values:
                if params and v[13] != params[0]:
                    continue
                by_model.setdefault((v[13], v[3]), []).append(v)
            self._result = [(*key, *_sums(rows), len(rows), *_cost(rows)) for key, rows in sorted(by_model.items())]
            return

        if "GROUP BY provider_id" in sql:
            by_provider = {}
            for v in values:
                by_provider.setdefault(v[13], []).append(v)
            self._result = [
                (provider_id, *_sums(rows), len(rows), *_cost(rows))
                for provider_id, rows in sorted(by_provider.items())
            ]
            return

        if "GROUP BY day" in sql:
            start, end, *provider = params
            by_day = {}
            for v in values:
                turn_ts = v[6]
                if not (start <= turn_ts < end) or (provider and v[13] != provider[0]):
                    continue
                # Force UTC before bucketing, matching the real SQL's
                # ``turn_ts AT TIME ZONE 'UTC'`` — otherwise a non-UTC-tz
                # turn_ts would bucket by the wrong calendar day here while
                # the real store still buckets correctly, masking a bug.
                day = turn_ts.astimezone(timezone.utc).date() if hasattr(turn_ts, "astimezone") else turn_ts
                by_day.setdefault(day, []).append(v)
            self._result = [(day, *_sums(rows), len(rows), *_cost(rows)) for day, rows in sorted(by_day.items())]
            return

        if "GROUP BY user_id" in sql:
            *provider, limit = params
            by_user = {}
            for v in values:
                if v[2] is not None and (not provider or v[13] == provider[0]):
                    by_user.setdefault(v[2], []).append(v)
            # Emulate ORDER BY (combined) DESC, user_id ASC: sort by the
            # ascending tie-breaker first, then stable-sort by the
            # descending primary key.
            ranked = sorted(by_user.items(), key=lambda kv: kv[0])
            ranked.sort(key=lambda kv: sum(_sums(kv[1])[:2]), reverse=True)
            self._result = [(user_id, *_sums(rows), *_cost(rows)) for user_id, rows in ranked[:limit]]
            return

        raise AssertionError(f"unrecognized query in fake cursor: {sql!r}")

    async def fetchall(self):
        return self._result


def _sums(rows):
    """Summed (input, output, cache_read, cache_write) tokens."""
    return [sum(v[i] for v in rows) for i in (4, 5, 7, 8)]


class _FakeConnection:
    def __init__(self, rows, executed_ddl, events):
        self._rows = rows
        self._executed_ddl = executed_ddl
        self._events = events
        self.commits = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def cursor(self):
        return _FakeCursor(self._rows, self._executed_ddl, self._events)

    async def commit(self):
        self.commits += 1


class _FakePool:
    """Stateful stand-in for ``psycopg_pool.AsyncConnectionPool``."""

    def __init__(self):
        self.rows = {}
        self.events = {}
        self.executed_ddl = []
        self.last_connection = None

    def connection(self):
        conn = _FakeConnection(self.rows, self.executed_ddl, self.events)
        self.last_connection = conn
        return conn


def _make_postgres_store():
    # Bypass __init__ so we don't require psycopg or a live server; inject
    # the fake pool that ``record_turn`` interacts with directly.
    store = PostgresTokenUsageStore.__new__(PostgresTokenUsageStore)
    store._pool = _FakePool()
    return store


async def test_postgres_record_turn_inserts_a_row():
    store = _make_postgres_store()
    ts = datetime(2026, 7, 8, 12, 0, 0, tzinfo=timezone.utc)

    await store.record_turn(
        turn_id="turn-1",
        session_id="sess-1",
        user_id="alice",
        model_id="us.anthropic.claude-sonnet-4-6",
        input_tokens=120,
        output_tokens=240,
        turn_ts=ts,
    )

    assert store._pool.rows["turn-1"] == (
        "turn-1",
        "sess-1",
        "alice",
        "us.anthropic.claude-sonnet-4-6",
        120,
        240,
        ts,
        0,
        0,
        None,
        None,
        None,
        True,
        "bedrock",
    )
    assert store._pool.last_connection.commits == 1


async def test_postgres_record_turn_persists_cache_token_counts():
    store = _make_postgres_store()
    ts = datetime(2026, 7, 8, 12, 0, 0, tzinfo=timezone.utc)

    await store.record_turn(
        turn_id="turn-1",
        session_id="sess-1",
        user_id="alice",
        model_id="model-a",
        input_tokens=1000,
        output_tokens=50,
        turn_ts=ts,
        cache_read_tokens=800,
        cache_write_tokens=150,
    )

    assert store._pool.rows["turn-1"][7:9] == (800, 150)


async def test_postgres_apply_schema_migrates_cache_token_columns():
    """Existing deployments already have ``token_usage``; the DDL applied on
    ``open()`` must idempotently add the cache-token columns to it."""
    store = _make_postgres_store()

    await store._apply_schema()

    (ddl,) = store._pool.executed_ddl
    normalized = " ".join(ddl.split())
    for column in ("cache_read_tokens", "cache_write_tokens"):
        assert f"ALTER TABLE token_usage ADD COLUMN IF NOT EXISTS {column} INTEGER NOT NULL DEFAULT 0" in normalized
    for column in ("estimated_cost_micros BIGINT", "currency TEXT", "pricing_revision TEXT"):
        assert f"ALTER TABLE token_usage ADD COLUMN IF NOT EXISTS {column}" in normalized
    assert "ALTER TABLE token_usage ADD COLUMN IF NOT EXISTS final BOOLEAN NOT NULL DEFAULT TRUE" in normalized
    assert "CREATE TABLE IF NOT EXISTS token_usage_events" in normalized
    assert (
        "ALTER TABLE token_usage_events ADD COLUMN IF NOT EXISTS cache_write_1h_tokens INTEGER NOT NULL DEFAULT 0"
        in normalized
    )
    # The rename is guarded so re-applying the DDL (every startup) is a no-op.
    assert "column_name = 'provider'" in normalized and "column_name = 'model_family'" in normalized
    assert "WHEN undefined_column THEN NULL" in normalized
    assert "ALTER TABLE token_usage_events RENAME COLUMN provider TO model_family" in normalized
    assert normalized.index("RENAME COLUMN provider TO model_family") > normalized.index(
        "CREATE TABLE IF NOT EXISTS token_usage_events"
    )
    assert "model_family TEXT NOT NULL" in normalized
    assert store._pool.last_connection.commits == 1


async def test_postgres_record_turn_upserts_pending_row_but_not_final_row():
    store = _make_postgres_store()
    ts = datetime(2026, 7, 1, tzinfo=timezone.utc)

    await store.record_turn("t1", "s", "alice", "model-a", 100, 10, ts, estimated_cost_micros=500, final=False)
    await store.record_turn("t1", "s", "alice", "model-a", 130, 14, ts, estimated_cost_micros=600, final=True)
    await store.record_turn("t1", "s", "alice", "model-a", 100, 10, ts, estimated_cost_micros=500, final=False)

    row = store._pool.rows["t1"]
    assert (row[4], row[5], row[9], row[12]) == (130, 14, 600, True)


async def test_postgres_record_events_inserts_each_event_once():
    store = _make_postgres_store()

    await store.record_events([_event("e1"), _event("e2")])
    await store.record_events([_event("e1")])

    assert sorted(store._pool.events) == ["e1", "e2"]
    assert store._pool.events["e1"][1:3] == ("t1", "chat")


async def test_postgres_duplicate_turn_id_does_not_overwrite():
    store = _make_postgres_store()
    ts = datetime.now(timezone.utc)

    await store.record_turn(
        turn_id="turn-1",
        session_id="sess-1",
        user_id="alice",
        model_id="model-a",
        input_tokens=10,
        output_tokens=20,
        turn_ts=ts,
        cache_read_tokens=4,
        cache_write_tokens=2,
    )
    # Same turn_id, different (bogus) counts — ON CONFLICT DO NOTHING must
    # leave the original row untouched.
    await store.record_turn(
        turn_id="turn-1",
        session_id="sess-1",
        user_id="alice",
        model_id="model-a",
        input_tokens=999,
        output_tokens=999,
        turn_ts=ts,
        cache_read_tokens=999,
        cache_write_tokens=999,
    )

    row = store._pool.rows["turn-1"]
    assert row[4] == 10
    assert row[5] == 20
    assert row[7:9] == (4, 2)


# ---------------------------------------------------------------------------
# Postgres store — query methods
# ---------------------------------------------------------------------------


async def _seed_postgres(store):
    ts1 = datetime(2026, 7, 1, 10, 0, 0, tzinfo=timezone.utc)
    ts2 = datetime(2026, 7, 1, 14, 0, 0, tzinfo=timezone.utc)
    ts3 = datetime(2026, 7, 2, 9, 0, 0, tzinfo=timezone.utc)
    await store.record_turn("t1", "sess-1", "alice", "model-a", 10, 20, ts1, cache_read_tokens=4, cache_write_tokens=2)
    # No cache counts supplied — both default to 0.
    await store.record_turn("t2", "sess-1", "alice", "model-b", 5, 5, ts2)
    await store.record_turn(
        "t3", "sess-2", "bob", "model-a", 100, 200, ts3, cache_read_tokens=60, cache_write_tokens=30
    )


async def test_postgres_list_by_user_returns_rows_newest_first():
    store = _make_postgres_store()
    await _seed_postgres(store)

    rows = await store.list_by_user("alice")

    assert rows == [
        {
            "session_id": "sess-1",
            "model_id": "model-b",
            "input_tokens": 5,
            "output_tokens": 5,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "turn_ts": "2026-07-01T14:00:00+00:00",
            "turn_id": "t2",
            **_UNPRICED_TURN,
        },
        {
            "session_id": "sess-1",
            "model_id": "model-a",
            "input_tokens": 10,
            "output_tokens": 20,
            "cache_read_tokens": 4,
            "cache_write_tokens": 2,
            "turn_ts": "2026-07-01T10:00:00+00:00",
            "turn_id": "t1",
            **_UNPRICED_TURN,
        },
    ]


async def test_postgres_list_by_user_rejects_invalid_pagination():
    store = _make_postgres_store()
    with pytest.raises(ValueError):
        await store.list_by_user("alice", limit=0)
    with pytest.raises(ValueError):
        await store.list_by_user("alice", offset=-1)


async def test_postgres_list_by_user_respects_limit_and_offset():
    store = _make_postgres_store()
    await _seed_postgres(store)

    first_page = await store.list_by_user("alice", limit=1, offset=0)
    second_page = await store.list_by_user("alice", limit=1, offset=1)

    assert len(first_page) == 1
    assert len(second_page) == 1
    assert first_page[0]["model_id"] == "model-b"
    assert second_page[0]["model_id"] == "model-a"


async def test_postgres_list_by_user_normalizes_turn_ts_to_utc():
    """``turn_ts`` must always be reported in UTC regardless of the
    timezone offset the driver returns it in — the underlying instant is
    the same, but a non-UTC offset would break parity with the SQLite
    backend (always UTC TEXT) and the documented UTC-consistency contract."""
    store = _make_postgres_store()
    non_utc_tz = timezone(timedelta(hours=2))
    await store.record_turn(
        turn_id="t-tz",
        session_id="sess-1",
        user_id="alice",
        model_id="model-a",
        input_tokens=1,
        output_tokens=2,
        turn_ts=datetime(2026, 7, 1, 12, 0, 0, tzinfo=non_utc_tz),
    )

    rows = await store.list_by_user("alice")

    assert rows == [
        {
            "session_id": "sess-1",
            "model_id": "model-a",
            "input_tokens": 1,
            "output_tokens": 2,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "turn_ts": "2026-07-01T10:00:00+00:00",
            "turn_id": "t-tz",
            **_UNPRICED_TURN,
        }
    ]


async def test_postgres_aggregate_by_model_sums_and_counts_per_model():
    store = _make_postgres_store()
    await _seed_postgres(store)

    rows = await store.aggregate_by_model()

    assert rows == [
        {
            "provider_id": "bedrock",
            "model_id": "model-a",
            "input_tokens": 110,
            "output_tokens": 220,
            "cache_read_tokens": 64,
            "cache_write_tokens": 32,
            "turn_count": 2,
            **_unpriced(2),
        },
        {
            "provider_id": "bedrock",
            "model_id": "model-b",
            "input_tokens": 5,
            "output_tokens": 5,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "turn_count": 1,
            **_unpriced(1),
        },
    ]


async def test_postgres_aggregate_by_day_buckets_by_date():
    store = _make_postgres_store()
    await _seed_postgres(store)

    rows = await store.aggregate_by_day(
        datetime(2026, 7, 1, tzinfo=timezone.utc),
        datetime(2026, 7, 3, tzinfo=timezone.utc),
    )

    assert rows == [
        {
            "date": "2026-07-01",
            "input_tokens": 15,
            "output_tokens": 25,
            "cache_read_tokens": 4,
            "cache_write_tokens": 2,
            "turn_count": 2,
            **_unpriced(2),
        },
        {
            "date": "2026-07-02",
            "input_tokens": 100,
            "output_tokens": 200,
            "cache_read_tokens": 60,
            "cache_write_tokens": 30,
            "turn_count": 1,
            **_unpriced(1),
        },
    ]


async def test_postgres_aggregate_by_day_rejects_end_not_after_start():
    store = _make_postgres_store()
    ts = datetime(2026, 7, 1, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        await store.aggregate_by_day(ts, ts)


async def test_postgres_aggregate_by_day_excludes_rows_outside_range():
    store = _make_postgres_store()
    await _seed_postgres(store)

    rows = await store.aggregate_by_day(
        datetime(2026, 7, 1, tzinfo=timezone.utc),
        datetime(2026, 7, 2, tzinfo=timezone.utc),
    )

    assert rows == [
        {
            "date": "2026-07-01",
            "input_tokens": 15,
            "output_tokens": 25,
            "cache_read_tokens": 4,
            "cache_write_tokens": 2,
            "turn_count": 2,
            **_unpriced(2),
        }
    ]


async def test_postgres_aggregate_by_day_buckets_by_utc_date_not_local():
    """A turn_ts whose *local* calendar date differs from its *UTC*
    calendar date must bucket under the UTC date, matching the real SQL's
    ``turn_ts AT TIME ZONE 'UTC'`` — not the tz the datetime happens to
    carry."""
    store = _make_postgres_store()
    # 2026-07-02T01:00:00+02:00 == 2026-07-01T23:00:00 UTC: local date is
    # July 2nd, UTC date is July 1st.
    non_utc_tz = timezone(timedelta(hours=2))
    await store.record_turn(
        "t1", "sess-1", "alice", "model-a", 10, 20, datetime(2026, 7, 2, 1, 0, 0, tzinfo=non_utc_tz)
    )

    rows = await store.aggregate_by_day(
        datetime(2026, 7, 1, tzinfo=timezone.utc),
        datetime(2026, 7, 2, tzinfo=timezone.utc),
    )

    assert rows == [
        {
            "date": "2026-07-01",
            "input_tokens": 10,
            "output_tokens": 20,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "turn_count": 1,
            **_unpriced(1),
        }
    ]


async def test_postgres_aggregate_by_user_ranks_by_combined_tokens_desc():
    store = _make_postgres_store()
    await _seed_postgres(store)

    rows = await store.aggregate_by_user()

    assert rows == [
        {
            "user_id": "bob",
            "input_tokens": 100,
            "output_tokens": 200,
            "cache_read_tokens": 60,
            "cache_write_tokens": 30,
            **_unpriced(1),
        },
        {
            "user_id": "alice",
            "input_tokens": 15,
            "output_tokens": 25,
            "cache_read_tokens": 4,
            "cache_write_tokens": 2,
            **_unpriced(2),
        },
    ]


async def test_postgres_aggregate_by_user_respects_limit():
    store = _make_postgres_store()
    await _seed_postgres(store)

    rows = await store.aggregate_by_user(limit=1)

    assert rows == [
        {
            "user_id": "bob",
            "input_tokens": 100,
            "output_tokens": 200,
            "cache_read_tokens": 60,
            "cache_write_tokens": 30,
            **_unpriced(1),
        }
    ]


async def test_postgres_aggregate_by_user_breaks_ties_by_user_id_ascending():
    store = _make_postgres_store()
    ts = datetime(2026, 7, 1, tzinfo=timezone.utc)
    await store.record_turn("t1", "sess-1", "carol", "model-a", 5, 5, ts)
    await store.record_turn("t2", "sess-2", "alice", "model-a", 5, 5, ts)
    await store.record_turn("t3", "sess-3", "bob", "model-a", 5, 5, ts)

    rows = await store.aggregate_by_user()

    assert [r["user_id"] for r in rows] == ["alice", "bob", "carol"]


async def test_postgres_aggregate_by_user_rejects_non_positive_limit():
    store = _make_postgres_store()
    with pytest.raises(ValueError):
        await store.aggregate_by_user(limit=0)


async def test_postgres_aggregate_by_user_excludes_anonymous_rows():
    store = _make_postgres_store()
    await store.record_turn("t-anon", "sess-3", None, "model-a", 500, 500, datetime(2026, 7, 3, tzinfo=timezone.utc))
    await _seed_postgres(store)

    rows = await store.aggregate_by_user()

    assert all(r["user_id"] is not None for r in rows)
    assert {r["user_id"] for r in rows} == {"alice", "bob"}


# ---------------------------------------------------------------------------
# provider_id (XMGPLAT-12424)
# ---------------------------------------------------------------------------

_TS = datetime(2026, 7, 1, 12, tzinfo=timezone.utc)


async def _seed_two_providers(store):
    await store.record_turn("t1", "s1", "alice", "model-a", 10, 5, _TS, provider_id="bedrock")
    await store.record_turn("t2", "s1", "alice", "openai:model-a", 20, 5, _TS, provider_id="openai")
    await store.record_turn("t3", "s2", "bob", "model-a", 40, 5, _TS, provider_id="gone")


def _by(rows, key):
    return {row[key]: row for row in rows}


async def test_record_turn_defaults_provider_id_to_default_provider():
    store = await _open_sqlite_store()
    try:
        await store.record_turn("t1", "s", "alice", "model-a", 1, 1, _TS)
        assert (await store.list_by_user("alice"))[0]["provider_id"] == "bedrock"
    finally:
        await store.close()


async def test_record_events_persists_provider_id():
    store = await _open_sqlite_store()
    try:
        await store.record_events([_event("e1", provider_id="openai"), _event("e2")])
        rows = store._conn.execute("SELECT id, provider_id FROM token_usage_events ORDER BY id").fetchall()
        assert rows == [("e1", "openai"), ("e2", "bedrock")]
    finally:
        await store.close()


@pytest.mark.parametrize("init_schema", [True, False])
async def test_open_adds_provider_id_and_backfills_legacy_rows(monkeypatch, init_schema):
    store = await _open_legacy_sqlite_store(monkeypatch, init_schema=init_schema)
    try:
        assert "provider_id" in _columns(store._conn)
        (legacy,) = await store.list_by_user("alice")
        assert legacy["provider_id"] == "bedrock"
    finally:
        await store.close()


@pytest.mark.parametrize("init_schema", [True, False])
async def test_open_adds_provider_id_to_legacy_events_and_backfills(monkeypatch, init_schema):
    legacy_conn = sqlite3.connect(":memory:", check_same_thread=False)
    legacy_conn.executescript(_LEGACY_EVENTS_DDL)
    legacy_conn.commit()
    monkeypatch.setattr(token_usage_sqlite_mod.sqlite3, "connect", lambda *args, **kwargs: legacy_conn)
    store = SQLiteTokenUsageStore(":memory:", init_schema=init_schema)
    await store.open()
    try:
        assert "provider_id" in _event_columns(store._conn)
        assert store._conn.execute("SELECT id, provider_id FROM token_usage_events").fetchall() == [
            ("legacy-e1", "bedrock")
        ]
    finally:
        await store.close()


async def test_provider_id_migration_is_idempotent_and_keeps_stored_ids():
    store = await _open_sqlite_store()
    try:
        await store.record_turn("t1", "s", "alice", "model-a", 1, 1, _TS, provider_id="openai")
        await store.record_events([_event("e1", provider_id="openai")])

        SQLiteTokenUsageStore._migrate_columns_locked(store._conn)
        SQLiteTokenUsageStore._migrate_events_columns_locked(store._conn)
        SQLiteTokenUsageStore._backfill_provider_id_locked(store._conn)

        assert _columns(store._conn).count("provider_id") == 1
        assert _event_columns(store._conn).count("provider_id") == 1
        assert (await store.list_by_user("alice"))[0]["provider_id"] == "openai"
        assert store._conn.execute("SELECT provider_id FROM token_usage_events").fetchall() == [("openai",)]
    finally:
        await store.close()


async def test_provider_backfill_skips_missing_tables():
    store = SQLiteTokenUsageStore(":memory:", init_schema=False)
    await store.open()
    await store.close()


async def test_aggregates_group_and_filter_by_provider():
    store = await _open_sqlite_store()
    try:
        await _seed_two_providers(store)

        by_provider = _by(await store.aggregate_by_provider(), "provider_id")
        assert {pid: row["input_tokens"] for pid, row in by_provider.items()} == {
            "bedrock": 10,
            "openai": 20,
            "gone": 40,
        }
        assert by_provider["gone"]["turn_count"] == 1

        by_model = await store.aggregate_by_model()
        assert [(r["provider_id"], r["model_id"]) for r in by_model] == [
            ("bedrock", "model-a"),
            ("gone", "model-a"),
            ("openai", "openai:model-a"),
        ]
        assert [r["model_id"] for r in await store.aggregate_by_model(provider_id="openai")] == ["openai:model-a"]

        day = (await store.aggregate_by_day(_TS - timedelta(days=1), _TS + timedelta(days=1), provider_id="gone"))[0]
        assert day["input_tokens"] == 40
        assert [r["user_id"] for r in await store.aggregate_by_user(provider_id="openai")] == ["alice"]
        assert [r["turn_id"] for r in await store.list_by_user("alice", provider_id="openai")] == ["t2"]
        assert await store.aggregate_by_model(provider_id="unknown") == []
    finally:
        await store.close()


async def test_postgres_record_turn_defaults_and_stores_provider_id():
    store = _make_postgres_store()

    await store.record_turn("t1", "s", "alice", "model-a", 1, 1, _TS)
    await store.record_turn("t2", "s", "alice", "model-a", 1, 1, _TS, provider_id="openai")
    await store.record_events([_event("e1", provider_id="openai")])

    assert (store._pool.rows["t1"][13], store._pool.rows["t2"][13]) == ("bedrock", "openai")
    assert store._pool.events["e1"][5] == "openai"


async def test_postgres_pending_upsert_keeps_provider_id():
    store = _make_postgres_store()

    await store.record_turn("t1", "s", "alice", "model-a", 1, 1, _TS, provider_id="openai", final=False)
    await store.record_turn("t1", "s", "alice", "model-a", 2, 1, _TS, provider_id="openai", final=True)

    assert store._pool.rows["t1"][13] == "openai"


async def test_postgres_apply_schema_adds_provider_id_and_backfills_null_rows_only():
    store = _make_postgres_store()
    store._pool.rows["old"] = ("old", "s", "alice", "model-a", 1, 1, _TS, 0, 0, None, None, None, True, None)
    store._pool.rows["new"] = ("new", "s", "alice", "model-a", 1, 1, _TS, 0, 0, None, None, None, True, "openai")
    store._pool.events["e-old"] = ("e-old", "t", "chat", "anthropic", "model-a", None)

    await store._apply_schema()

    (ddl,) = store._pool.executed_ddl
    normalized = " ".join(ddl.split())
    assert "ALTER TABLE token_usage ADD COLUMN IF NOT EXISTS provider_id TEXT" in normalized
    assert "ALTER TABLE token_usage_events ADD COLUMN IF NOT EXISTS provider_id TEXT" in normalized
    assert (store._pool.rows["old"][13], store._pool.rows["new"][13]) == ("bedrock", "openai")
    assert store._pool.events["e-old"][5] == "bedrock"


async def test_postgres_aggregates_group_and_filter_by_provider():
    store = _make_postgres_store()
    await _seed_two_providers(store)

    by_provider = _by(await store.aggregate_by_provider(), "provider_id")
    assert {pid: row["input_tokens"] for pid, row in by_provider.items()} == {
        "bedrock": 10,
        "openai": 20,
        "gone": 40,
    }
    assert [(r["provider_id"], r["model_id"]) for r in await store.aggregate_by_model(provider_id="openai")] == [
        ("openai", "openai:model-a")
    ]
    day = await store.aggregate_by_day(_TS - timedelta(days=1), _TS + timedelta(days=1), provider_id="gone")
    assert day[0]["input_tokens"] == 40
    assert [r["user_id"] for r in await store.aggregate_by_user(provider_id="openai")] == ["alice"]
    assert [r["turn_id"] for r in await store.list_by_user("alice", provider_id="openai")] == ["t2"]
