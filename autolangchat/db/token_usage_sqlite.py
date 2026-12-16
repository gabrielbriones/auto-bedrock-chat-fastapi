"""
SQLite-backed TokenUsageStore.

Zero-config implementation of the async
:class:`~.token_usage_base.BaseTokenUsageStore` interface using SQLite.
Uses the stdlib ``sqlite3`` module wrapped in :func:`asyncio.to_thread`
without adding a third-party async-SQLite dependency. Mirrors the
lifecycle/concurrency approach of :class:`~.feedback_sqlite.SQLiteFeedbackStore`.

Schema lives at
``autolangchat/db/sql/token_usage_schema_sqlite.sql``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import threading
from datetime import datetime, timezone
from importlib import resources
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence

from ..providers.registry import default_provider_id
from .token_usage_base import BaseTokenUsageStore

if TYPE_CHECKING:
    from ..usage.ledger import UsageEvent

logger = logging.getLogger(__name__)

# Summed cost of priced turns, the count of unpriced turns, and the shared currency. Cost and
# currency are NULL when no turn is priced or the priced turns span more than one currency.
_COST_AGGREGATES = (
    "CASE WHEN MIN(currency) = MAX(currency) THEN SUM(estimated_cost_micros) END, "
    "SUM(CASE WHEN estimated_cost_micros IS NULL THEN 1 ELSE 0 END), "
    "CASE WHEN MIN(currency) = MAX(currency) THEN MIN(currency) END"
)

# Single source of truth for columns added after ``token_usage`` first shipped;
# they are intentionally absent from the .sql DDL. Cache counts are SUBSETS of
# input_tokens (see token_usage_schema.sql).
_ADDED_COLUMNS = (
    ("cache_read_tokens", "INTEGER NOT NULL DEFAULT 0 CHECK (cache_read_tokens >= 0)"),
    ("cache_write_tokens", "INTEGER NOT NULL DEFAULT 0 CHECK (cache_write_tokens >= 0)"),
    ("estimated_cost_micros", "INTEGER CHECK (estimated_cost_micros IS NULL OR estimated_cost_micros >= 0)"),
    ("currency", "TEXT"),
    ("pricing_revision", "TEXT"),
    # Rows written before this column existed were complete when written.
    ("final", "INTEGER NOT NULL DEFAULT 1 CHECK (final IN (0, 1))"),
    # NULL until the open-time backfill.
    ("provider_id", "TEXT"),
)

_EVENTS_ADDED_COLUMNS = (("provider_id", "TEXT"),)


def _provider_clause(provider_id: Optional[str], keyword: str) -> "tuple[str, tuple]":
    """``WHERE``/``AND`` clause (possibly empty) and params restricting rows to ``provider_id``."""
    return (f"{keyword} provider_id = ?", (provider_id,)) if provider_id else ("", ())


def _dt_to_iso(value: datetime) -> str:
    """Serialize a datetime to a UTC ISO-8601 string.

    SQLite compares ``turn_ts`` as TEXT, so lexical order must match
    chronological order. Mixing tz-aware values with different offsets (or
    mixing aware and naive) would break ``ORDER BY``/range-filter results.
    We normalize to UTC and emit a fixed-width ``+00:00`` suffix so every
    row sorts correctly.

    Naive datetimes are *assumed* to be in the local timezone (matching
    ``datetime.now()`` without ``astimezone()``) and converted to UTC
    before formatting.
    """
    if value.tzinfo is None:
        value = value.astimezone()  # attach local tz
    return value.astimezone(timezone.utc).isoformat()


class SQLiteTokenUsageStore(BaseTokenUsageStore):
    """Async SQLite-backed token-usage store.

    Parameters
    ----------
    db_path:
        Filesystem path to the SQLite database. Parent directories are
        created on :meth:`open`. Use ``":memory:"`` for ephemeral test
        databases.
    init_schema:
        When True (default), apply ``token_usage_schema_sqlite.sql`` on
        :meth:`open`. The DDL uses ``IF NOT EXISTS`` so it's safe to re-run.
        Independently of this flag, :meth:`open` then adds any columns from
        ``_ADDED_COLUMNS`` (e.g. ``cache_read_tokens``) missing from an
        existing ``token_usage`` table, mirroring
        :class:`~.feedback_sqlite.SQLiteFeedbackStore`'s column migrations.

    Concurrency
    -----------
    A single :class:`sqlite3.Connection` opened with
    ``check_same_thread=False`` is shared across asyncio worker threads and
    serialized by a :class:`threading.Lock`. All blocking calls run via
    :func:`asyncio.to_thread`. WAL mode is enabled for concurrent reads.
    """

    SCHEMA_RESOURCE = ("autolangchat.db.sql", "token_usage_schema_sqlite.sql")

    def __init__(self, db_path: str, init_schema: bool = True) -> None:
        self._db_path = db_path
        self._init_schema = init_schema
        self._lock = threading.Lock()
        self._conn: Optional[sqlite3.Connection] = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def open(self) -> None:
        await asyncio.to_thread(self._ensure_open_sync)
        logger.info(
            "SQLiteTokenUsageStore ready (db_path=%s, init_schema=%s)",
            self._db_path,
            self._init_schema,
        )

    def _ensure_open_sync(self) -> None:
        """Idempotently open the SQLite connection.

        Called both from :meth:`open` (eager, via the FastAPI startup event
        when the host app uses ``on_event``) and from
        :meth:`_execute_write` (lazy fallback for hosts that use
        ``lifespan=`` — FastAPI silently ignores ``on_event`` registrations
        once a lifespan is set, so eager open cannot be relied on).
        """
        if self._conn is not None:
            return
        # Serialize the bootstrap so two concurrent first-use calls don't
        # race to connect / apply the DDL.
        with self._lock:
            if self._conn is not None:
                return
            self._open_sync_locked()

    def _open_sync_locked(self) -> None:
        if self._db_path != ":memory:":
            parent = os.path.dirname(self._db_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
        # ``check_same_thread=False`` is required because asyncio.to_thread
        # may execute callbacks on different worker threads. The lock above
        # serializes all access to keep sqlite3 happy.
        conn = sqlite3.connect(self._db_path, check_same_thread=False)
        # WAL improves concurrent read performance and reduces "database is
        # locked" errors under light write contention. Skip for in-memory
        # because journal_mode is irrelevant there.
        if self._db_path != ":memory:":
            try:
                conn.execute("PRAGMA journal_mode = WAL")
            except sqlite3.DatabaseError:
                # Some filesystems (e.g. NFS) reject WAL; fall back silently.
                pass
        if self._init_schema:
            ddl = resources.files(self.SCHEMA_RESOURCE[0]).joinpath(self.SCHEMA_RESOURCE[1]).read_text(encoding="utf-8")
            conn.executescript(ddl)
            conn.commit()
        self._migrate_columns_locked(conn)
        self._rename_events_provider_column_locked(conn)
        self._migrate_events_columns_locked(conn)
        self._backfill_provider_id_locked(conn)
        self._conn = conn

    @staticmethod
    def _rename_events_provider_column_locked(conn: sqlite3.Connection) -> None:
        """Idempotently rename ``token_usage_events.provider`` to ``model_family``.

        SQLite has no ``RENAME COLUMN IF EXISTS``, so the column list is checked
        under a write lock; ``CREATE TABLE IF NOT EXISTS`` alone never renames it.
        """
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = {row[1] for row in conn.execute("PRAGMA table_info(token_usage_events)")}
            if "provider" in existing and "model_family" not in existing:
                conn.execute("ALTER TABLE token_usage_events RENAME COLUMN provider TO model_family")
                logger.info("Migrated token_usage_events table: renamed column provider to model_family")

    @staticmethod
    def _migrate_columns_locked(conn: sqlite3.Connection) -> None:
        """Idempotently add ``_ADDED_COLUMNS`` missing from the table."""
        SQLiteTokenUsageStore._add_missing_columns_locked(conn, "token_usage", _ADDED_COLUMNS)

    @staticmethod
    def _migrate_events_columns_locked(conn: sqlite3.Connection) -> None:
        """Idempotently add ``_EVENTS_ADDED_COLUMNS`` missing from ``token_usage_events``."""
        SQLiteTokenUsageStore._add_missing_columns_locked(conn, "token_usage_events", _EVENTS_ADDED_COLUMNS)

    @staticmethod
    def _backfill_provider_id_locked(conn: sqlite3.Connection) -> None:
        """Set ``provider_id`` on pre-existing rows to the default provider (idempotent)."""
        provider_id = default_provider_id()
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            for table in ("token_usage", "token_usage_events"):
                if "provider_id" not in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}:
                    continue  # table not created yet (init_schema=False on a fresh DB)
                cur = conn.execute(
                    f"UPDATE {table} SET provider_id = ? WHERE provider_id IS NULL", (provider_id,)
                )  # nosec B608
                if cur.rowcount > 0:
                    logger.info("Backfilled provider_id=%s on %d %s row(s)", provider_id, cur.rowcount, table)

    @staticmethod
    def _add_missing_columns_locked(conn: sqlite3.Connection, table: str, columns: Sequence["tuple[str, str]"]) -> None:
        # Write-lock before reading the schema so another process opening the same
        # file can't add the same column in between (duplicate column name).
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            if not existing:
                # Table not created yet (init_schema=False on a fresh DB).
                return
            for name, ddl in columns:
                if name not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")  # nosec B608
                    logger.info("Migrated %s table: added column %s", table, name)

    async def close(self) -> None:
        await asyncio.to_thread(self._close_sync)

    def _close_sync(self) -> None:
        if self._conn is not None:
            with self._lock:
                self._conn.close()
                self._conn = None

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    async def record_turn(
        self,
        turn_id: str,
        session_id: str,
        user_id: Optional[str],
        model_id: str,
        input_tokens: int,
        output_tokens: int,
        turn_ts: datetime,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        estimated_cost_micros: Optional[int] = None,
        currency: Optional[str] = None,
        pricing_revision: Optional[str] = None,
        final: bool = True,
        provider_id: Optional[str] = None,
    ) -> None:
        sql = """
            INSERT INTO token_usage
                (id, session_id, user_id, model_id, input_tokens, output_tokens, turn_ts,
                 cache_read_tokens, cache_write_tokens, estimated_cost_micros, currency,
                 pricing_revision, final, provider_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (id) DO UPDATE SET
                input_tokens = excluded.input_tokens,
                output_tokens = excluded.output_tokens,
                cache_read_tokens = excluded.cache_read_tokens,
                cache_write_tokens = excluded.cache_write_tokens,
                estimated_cost_micros = excluded.estimated_cost_micros,
                currency = excluded.currency,
                pricing_revision = excluded.pricing_revision,
                final = excluded.final
            WHERE token_usage.final = 0
        """
        params = (
            turn_id,
            session_id,
            user_id,
            model_id,
            input_tokens,
            output_tokens,
            _dt_to_iso(turn_ts),
            cache_read_tokens,
            cache_write_tokens,
            estimated_cost_micros,
            currency,
            pricing_revision,
            int(final),
            provider_id or default_provider_id(),
        )
        await asyncio.to_thread(self._execute_write, sql, params)

    async def record_events(self, events: Sequence[UsageEvent]) -> None:
        if not events:
            return
        sql = """
            INSERT OR IGNORE INTO token_usage_events
                (id, turn_id, purpose, model_family, model_id, provider_id, input_tokens, output_tokens,
                 cache_read_tokens, cache_write_tokens, cache_write_1h_tokens, event_ts)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        rows = [
            (
                e.event_id,
                e.turn_id,
                e.purpose,
                e.model_family,
                e.model_id,
                e.provider_id,
                e.input_tokens,
                e.output_tokens,
                e.cache_read_tokens,
                e.cache_write_tokens,
                e.cache_write_1h_tokens,
                _dt_to_iso(e.ts),
            )
            for e in events
        ]
        await asyncio.to_thread(self._execute_many, sql, rows)

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    async def list_by_user(
        self,
        user_id: str,
        limit: int = 50,
        offset: int = 0,
        provider_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if limit <= 0:
            raise ValueError("limit must be positive")
        if offset < 0:
            raise ValueError("offset must be non-negative")
        provider_sql, provider_params = _provider_clause(provider_id, "AND")
        sql = f"""
            SELECT session_id, model_id, input_tokens, output_tokens,
                   cache_read_tokens, cache_write_tokens, turn_ts,
                   id, estimated_cost_micros, currency, pricing_revision, final, provider_id
            FROM token_usage
            WHERE user_id = ? {provider_sql}
            ORDER BY turn_ts DESC, id ASC
            LIMIT ? OFFSET ?
        """  # nosec B608 - provider_sql is a constant fragment
        rows = await asyncio.to_thread(self._fetchall, sql, (user_id, *provider_params, limit, offset))
        return [
            {
                "session_id": r[0],
                "model_id": r[1],
                "input_tokens": r[2],
                "output_tokens": r[3],
                "cache_read_tokens": r[4],
                "cache_write_tokens": r[5],
                "turn_ts": r[6],
                "turn_id": r[7],
                "estimated_cost_micros": r[8],
                "currency": r[9],
                "pricing_revision": r[10],
                "final": bool(r[11]),
                "provider_id": r[12],
            }
            for r in rows
        ]

    async def aggregate_by_model(self, provider_id: Optional[str] = None) -> List[Dict[str, Any]]:
        where, params = _provider_clause(provider_id, "WHERE")
        sql = f"""
            SELECT provider_id, model_id, SUM(input_tokens), SUM(output_tokens),
                   SUM(cache_read_tokens), SUM(cache_write_tokens), COUNT(*),
                   {_COST_AGGREGATES}
            FROM token_usage
            {where}
            GROUP BY provider_id, model_id
            ORDER BY provider_id ASC, model_id ASC
        """  # nosec B608 - where is a constant fragment
        rows = await asyncio.to_thread(self._fetchall, sql, params)
        return [
            {
                "provider_id": r[0],
                "model_id": r[1],
                "input_tokens": r[2],
                "output_tokens": r[3],
                "cache_read_tokens": r[4],
                "cache_write_tokens": r[5],
                "turn_count": r[6],
                "estimated_cost_micros": r[7],
                "unpriced_turn_count": r[8],
                "currency": r[9],
            }
            for r in rows
        ]

    async def aggregate_by_provider(self) -> List[Dict[str, Any]]:
        sql = f"""
            SELECT provider_id, SUM(input_tokens), SUM(output_tokens),
                   SUM(cache_read_tokens), SUM(cache_write_tokens), COUNT(*),
                   {_COST_AGGREGATES}
            FROM token_usage
            GROUP BY provider_id
            ORDER BY provider_id ASC
        """  # nosec B608 - constant fragments only
        rows = await asyncio.to_thread(self._fetchall, sql, ())
        return [
            {
                "provider_id": r[0],
                "input_tokens": r[1],
                "output_tokens": r[2],
                "cache_read_tokens": r[3],
                "cache_write_tokens": r[4],
                "turn_count": r[5],
                "estimated_cost_micros": r[6],
                "unpriced_turn_count": r[7],
                "currency": r[8],
            }
            for r in rows
        ]

    async def aggregate_by_day(
        self,
        start: datetime,
        end: datetime,
        provider_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if end <= start:
            raise ValueError("end must be after start")
        provider_sql, provider_params = _provider_clause(provider_id, "AND")
        sql = f"""
            SELECT substr(turn_ts, 1, 10) AS day, SUM(input_tokens), SUM(output_tokens),
                   SUM(cache_read_tokens), SUM(cache_write_tokens), COUNT(*),
                   {_COST_AGGREGATES}
            FROM token_usage
            WHERE turn_ts >= ? AND turn_ts < ? {provider_sql}
            GROUP BY day
            ORDER BY day ASC
        """  # nosec B608 - provider_sql is a constant fragment
        rows = await asyncio.to_thread(self._fetchall, sql, (_dt_to_iso(start), _dt_to_iso(end), *provider_params))
        return [
            {
                "date": r[0],
                "input_tokens": r[1],
                "output_tokens": r[2],
                "cache_read_tokens": r[3],
                "cache_write_tokens": r[4],
                "turn_count": r[5],
                "estimated_cost_micros": r[6],
                "unpriced_turn_count": r[7],
                "currency": r[8],
            }
            for r in rows
        ]

    async def aggregate_by_user(self, limit: int = 10, provider_id: Optional[str] = None) -> List[Dict[str, Any]]:
        if limit <= 0:
            raise ValueError("limit must be positive")
        provider_sql, provider_params = _provider_clause(provider_id, "AND")
        sql = f"""
            SELECT user_id, SUM(input_tokens), SUM(output_tokens),
                   SUM(cache_read_tokens), SUM(cache_write_tokens),
                   {_COST_AGGREGATES}
            FROM token_usage
            WHERE user_id IS NOT NULL {provider_sql}
            GROUP BY user_id
            ORDER BY (SUM(input_tokens) + SUM(output_tokens)) DESC, user_id ASC
            LIMIT ?
        """  # nosec B608 - provider_sql is a constant fragment
        rows = await asyncio.to_thread(self._fetchall, sql, (*provider_params, limit))
        return [
            {
                "user_id": r[0],
                "input_tokens": r[1],
                "output_tokens": r[2],
                "cache_read_tokens": r[3],
                "cache_write_tokens": r[4],
                "estimated_cost_micros": r[5],
                "unpriced_turn_count": r[6],
                "currency": r[7],
            }
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Internal helpers (run inside ``asyncio.to_thread``)
    # ------------------------------------------------------------------

    def _execute_write(self, sql: str, params: tuple) -> None:
        self._ensure_open_sync()
        assert self._conn is not None  # narrow type for mypy / static checkers
        with self._lock:
            try:
                self._conn.execute(sql, params)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def _execute_many(self, sql: str, rows: List[tuple]) -> None:
        self._ensure_open_sync()
        assert self._conn is not None
        with self._lock:
            try:
                self._conn.executemany(sql, rows)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def _fetchall(self, sql: str, params: tuple) -> List[tuple]:
        self._ensure_open_sync()
        assert self._conn is not None
        with self._lock:
            cur = self._conn.execute(sql, params)
            return cur.fetchall()
