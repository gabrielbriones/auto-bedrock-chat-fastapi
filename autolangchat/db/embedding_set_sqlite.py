"""SQLite + sqlite-vec embedding-set store; shares :class:`~autolangchat.db.kb_sqlite.SQLiteKBStore`'s connection."""

from __future__ import annotations

import re
import sqlite3
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from ..embeddings.sets import EmbeddingSet, EmbeddingSetStatus
from ..providers.base import ModelRef
from .embedding_set_sql import SqlEmbeddingSetStore

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows: the lock is per process only
    fcntl = None  # type: ignore[assignment]

_SCHEMA = Path(__file__).resolve().parent / "sql" / "embedding_set_schema_sqlite.sql"
_LEGACY_TABLE = "vec_chunks"
_FLOAT_COLUMN = re.compile(r"embedding\s+float\[(\d+)\]", re.IGNORECASE)


class SQLiteEmbeddingSetStore(SqlEmbeddingSetStore):
    """Sets on the knowledge base's own SQLite connection, serialized by its lock.

    Each set's vectors are a sqlite-vec ``vec0`` table; a trigger per set removes a chunk's vector when the chunk
    is deleted (SQLite does not enforce foreign keys by default).
    """

    def __init__(self, connection: sqlite3.Connection, lock: threading.RLock):
        self._conn = connection
        self._lock = lock
        self._build_lock = threading.Lock()
        with self._lock:
            self._conn.executescript(_SCHEMA.read_text())
            database_file = next(row[2] for row in self._conn.execute("PRAGMA database_list") if row[1] == "main")
        # Empty for an in-memory database, which no other process can open.
        self._lock_file = f"{database_file}.build-lock" if database_file else None

    @contextmanager
    def build_lock(self) -> Iterator[bool]:
        """A lock on a file next to the database, shared by every process using it (the app, the ``kb`` CLI)."""
        if not self._build_lock.acquire(blocking=False):
            yield False
            return
        try:
            if self._lock_file is None or fcntl is None:
                yield True
                return
            with open(self._lock_file, "a") as handle:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    acquired = False
                else:
                    acquired = True
                # Closing the file releases the lock.
                yield acquired
        finally:
            self._build_lock.release()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Cursor]:
        with self._lock:
            cursor = self._conn.cursor()
            # sqlite3 only begins at a data change; take the write lock first so the CLI and the app see reads and
            # writes of one call as a unit.
            if not self._conn.in_transaction:
                cursor.execute("BEGIN IMMEDIATE")
            try:
                yield cursor
            except BaseException:
                self._conn.rollback()
                raise
            self._conn.commit()

    def _insert_set_row(
        self, cursor: sqlite3.Cursor, ref: ModelRef, dimensions: int, fingerprint: str, status: EmbeddingSetStatus
    ) -> int:
        cursor.execute(
            "INSERT INTO embedding_sets (provider_id, model_id, dimensions, fingerprint, status) VALUES (?, ?, ?, ?, ?)",
            (ref.provider_id, ref.model_id, dimensions, fingerprint, status.value),
        )
        return int(cursor.lastrowid)

    def _create_vector_table(self, cursor: sqlite3.Cursor, embedding_set: EmbeddingSet) -> None:
        table = self.vector_table(embedding_set)
        cursor.execute(
            f"CREATE VIRTUAL TABLE IF NOT EXISTS {table} USING vec0("
            f"chunk_id TEXT PRIMARY KEY, embedding FLOAT[{int(embedding_set.dimensions)}])"
        )
        cursor.execute(
            f"CREATE TRIGGER IF NOT EXISTS trg_{table}_chunk_delete AFTER DELETE ON chunks "
            f"BEGIN DELETE FROM {table} WHERE chunk_id = OLD.id; END"
        )

    def _drop_vector_table(self, cursor: sqlite3.Cursor, embedding_set: EmbeddingSet) -> None:
        table = self.vector_table(embedding_set)
        cursor.execute(f"DROP TRIGGER IF EXISTS trg_{table}_chunk_delete")
        cursor.execute(f"DROP TABLE IF EXISTS {table}")

    def _write_vectors(
        self, cursor: sqlite3.Cursor, embedding_set: EmbeddingSet, vectors: Mapping[str, Sequence[float]]
    ) -> None:
        table = self.vector_table(embedding_set)
        # vec0 tables support neither INSERT OR REPLACE nor upserts: delete, then insert.
        cursor.executemany(f"DELETE FROM {table} WHERE chunk_id = ?", [(chunk_id,) for chunk_id in vectors])
        cursor.executemany(
            f"INSERT INTO {table} (chunk_id, embedding) VALUES (?, ?)",
            [(chunk_id, _float32_bytes(vector)) for chunk_id, vector in vectors.items()],
        )

    def legacy_dimensions(self) -> int | None:
        with self._transaction() as cursor:
            cursor.execute("SELECT sql FROM sqlite_master WHERE name = ?", (_LEGACY_TABLE,))
            row = cursor.fetchone()
        match = _FLOAT_COLUMN.search(row[0] or "") if row else None
        return int(match.group(1)) if match else None

    def _count_legacy_vectors(self) -> int:
        with self._transaction() as cursor:
            cursor.execute(f"SELECT COUNT(*) FROM {_LEGACY_TABLE} v JOIN chunks c ON c.id = v.chunk_id")
            return int(cursor.fetchone()[0])

    def _copy_legacy_vectors(self, cursor: sqlite3.Cursor, embedding_set: EmbeddingSet) -> None:
        table = self.vector_table(embedding_set)
        cursor.execute(f"DELETE FROM {table} WHERE chunk_id IN (SELECT chunk_id FROM {_LEGACY_TABLE})")
        cursor.execute(
            f"INSERT INTO {table} (chunk_id, embedding) "
            f"SELECT v.chunk_id, v.embedding FROM {_LEGACY_TABLE} v JOIN chunks c ON c.id = v.chunk_id "
            # Ingestion stores an all-zero vector when embedding a chunk failed: leave those to be re-embedded.
            "WHERE v.embedding != zeroblob(length(v.embedding))"
        )


def _float32_bytes(vector: Sequence[float]) -> bytes:
    return np.asarray(vector, dtype=np.float32).tobytes()
