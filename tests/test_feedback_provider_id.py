"""XMGPLAT-12424 -- ``provider_id`` on feedback rows (SQLite and Postgres).

The SQLite cases run against real database files, including a table created
before the column existed; the Postgres store has no live server in CI, so its
connection layer is faked.
"""

import sqlite3
import sys
from uuid import uuid4

# Sibling test modules install lightweight ``autolangchat`` package stubs into ``sys.modules`` at
# import time; drop them so this file always gets the genuine package.
for _name in [n for n in list(sys.modules) if n == "autolangchat" or n.startswith("autolangchat.")]:
    if getattr(sys.modules.get(_name), "__spec__", None) is None:
        del sys.modules[_name]

from autolangchat.db.feedback_postgres import PostgresFeedbackStore  # noqa: E402
from autolangchat.db.feedback_sqlite import SQLiteFeedbackStore  # noqa: E402
from autolangchat.models import FeedbackEntry, Rating  # noqa: E402

_LEGACY_ID = str(uuid4())

# ``feedback`` as it was before conversation_history, entry_metadata, the synthesis columns and provider_id.
_LEGACY_DDL = f"""
    CREATE TABLE feedback (
        id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL,
        user_id TEXT NOT NULL,
        query TEXT NOT NULL,
        ai_response TEXT NOT NULL,
        rating TEXT NOT NULL,
        score INTEGER,
        correction_text TEXT,
        user_comment TEXT,
        kb_sources_used TEXT NOT NULL DEFAULT '[]',
        model_id TEXT NOT NULL,
        review_status TEXT NOT NULL DEFAULT 'pending_review',
        reviewer_id TEXT,
        reviewer_tags TEXT NOT NULL DEFAULT '[]',
        reviewer_comment TEXT,
        reviewed_at TEXT,
        created_at TEXT NOT NULL
    );
    INSERT INTO feedback (id, session_id, user_id, query, ai_response, rating, model_id, created_at)
    VALUES ('{_LEGACY_ID}', 's', 'alice', 'q', 'a', 'negative', 'model-a', '2026-06-30T08:00:00+00:00');
"""


def _entry(**kwargs):
    values = {
        "session_id": "s",
        "user_id": "alice",
        "query": "q",
        "ai_response": "a",
        "rating": Rating.POSITIVE,
        "model_id": "model-a",
    }
    values.update(kwargs)
    return FeedbackEntry(**values)


def _provider_ids(path):
    conn = sqlite3.connect(path)
    try:
        return dict(conn.execute("SELECT id, provider_id FROM feedback").fetchall())
    finally:
        conn.close()


async def test_sqlite_stores_the_given_provider_id_and_defaults_the_rest(tmp_path):
    store = SQLiteFeedbackStore(str(tmp_path / "fb.db"))
    await store.open()
    try:
        explicit = await store.create(_entry(provider_id="openai"))
        default = await store.create(_entry())

        assert explicit.provider_id == "openai"
        assert default.provider_id == "bedrock"
    finally:
        await store.close()


async def test_sqlite_open_adds_provider_id_to_a_legacy_table_and_backfills_it(tmp_path):
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript(_LEGACY_DDL)
    conn.close()

    store = SQLiteFeedbackStore(str(path))
    await store.open()
    try:
        assert _provider_ids(path) == {_LEGACY_ID: "bedrock"}
        created = await store.create(_entry(provider_id="openai"))
    finally:
        await store.close()

    # Re-opening re-runs the migration: the column is not added twice and stored ids survive.
    store = SQLiteFeedbackStore(str(path))
    await store.open()
    try:
        assert _provider_ids(path) == {_LEGACY_ID: "bedrock", str(created.id): "openai"}
    finally:
        await store.close()


async def test_sqlite_open_skips_the_migration_when_the_table_does_not_exist():
    store = SQLiteFeedbackStore(":memory:", init_schema=False)
    await store.open()
    await store.close()


class _Cursor:
    def __init__(self, log):
        self._log = log
        self.rowcount = 2

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, sql, params=None):
        self._log.append((" ".join(sql.split()), params))


class _Connection:
    def __init__(self, log):
        self._log = log

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def cursor(self):
        return _Cursor(self._log)

    async def commit(self):
        self._log.append(("COMMIT", None))


class _Pool:
    def __init__(self):
        self.log = []

    def connection(self):
        return _Connection(self.log)


def _postgres_store():
    store = PostgresFeedbackStore.__new__(PostgresFeedbackStore)
    store._pool = _Pool()
    return store


async def test_postgres_backfill_only_touches_rows_without_a_provider():
    store = _postgres_store()

    await store._backfill_provider_id()

    assert store._pool.log == [
        ("UPDATE feedback SET provider_id = %s WHERE provider_id IS NULL", ("bedrock",)),
        ("COMMIT", None),
    ]


def test_postgres_schema_adds_the_provider_id_column_idempotently():
    from importlib import resources

    ddl = resources.files("autolangchat.db.sql").joinpath("feedback_schema.sql").read_text(encoding="utf-8")

    assert "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS provider_id TEXT" in " ".join(ddl.split())
