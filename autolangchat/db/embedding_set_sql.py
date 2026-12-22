"""SQL shared by the SQLite and PostgreSQL embedding-set stores.

Each set's vectors live in their own table, ``kb_vectors_<set id>``, because a vector column has a fixed width
(pgvector's ``vector(n)``, sqlite-vec's ``FLOAT[n]``) and sets of different models differ in width. Set ids are
never reused, so neither are table names. The set registry (``embedding_sets``) and per-chunk statuses
(``embedding_set_chunks``) are plain tables with the same layout in both databases.

Statements are written with ``?`` placeholders; :attr:`SqlEmbeddingSetStore.PARAM` is the backend's own.
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from typing import Any

from ..embeddings.sets import ChunkEmbeddingStatus, ChunkText, EmbeddingSet, EmbeddingSetProgress, EmbeddingSetStatus
from ..providers.base import ModelRef
from .embedding_set_base import BaseEmbeddingSetStore
from .kb_source_types import coerce_utc_datetime

_SET_COLUMNS = "id, provider_id, model_id, dimensions, status, error, created_at, updated_at, fingerprint"

# The one migration recorded in ``embedding_set_migrations``.
_LEGACY_IMPORT = "legacy_import"

# Upsert of one chunk's status. SQLite needs the WHERE of INSERT ... SELECT ... ON CONFLICT; PostgreSQL accepts it.
_UPSERT_STATUS = """
    ON CONFLICT (set_id, chunk_id) DO UPDATE SET
        status = excluded.status, attempts = 0, error = NULL, updated_at = CURRENT_TIMESTAMP
"""


# The knowledge-base chunks a set does not track yet (set id parameter).
_UNTRACKED_CHUNKS = (
    "FROM chunks c WHERE NOT EXISTS (SELECT 1 FROM embedding_set_chunks s WHERE s.set_id = ? AND s.chunk_id = c.id)"
)


class SqlEmbeddingSetStore(BaseEmbeddingSetStore):
    """Embedding-set store over a DB-API connection; backends add the vector tables and transactions."""

    PARAM = "?"
    # Appended to the read of chunks about to receive results, so they cannot change before the commit.
    LOCK_ROWS = ""

    @staticmethod
    def vector_table(embedding_set: EmbeddingSet) -> str:
        """The table holding ``embedding_set``'s vectors (``chunk_id``, ``embedding``)."""
        return f"kb_vectors_{int(embedding_set.id)}"

    def _sql(self, statement: str) -> str:
        return statement if self.PARAM == "?" else statement.replace("?", self.PARAM)

    # -- backend hooks --------------------------------------------------------------------------------------------

    @abstractmethod
    def _transaction(self) -> AbstractContextManager[Any]:
        """A cursor whose statements commit together on exit, or roll back on an exception."""

    @abstractmethod
    def _insert_set_row(
        self, cursor: Any, ref: ModelRef, dimensions: int, fingerprint: str, status: EmbeddingSetStatus
    ) -> int:
        """Insert a registry row; return its id."""

    @abstractmethod
    def _create_vector_table(self, cursor: Any, embedding_set: EmbeddingSet) -> None:
        """Create the set's vector table (and its index)."""

    @abstractmethod
    def _drop_vector_table(self, cursor: Any, embedding_set: EmbeddingSet) -> None:
        """Drop the set's vector table."""

    @abstractmethod
    def _write_vectors(self, cursor: Any, embedding_set: EmbeddingSet, vectors: Mapping[str, Sequence[float]]) -> None:
        """Insert or replace vectors in the set's table."""

    @abstractmethod
    def _copy_legacy_vectors(self, cursor: Any, embedding_set: EmbeddingSet) -> None:
        """Insert or replace the original embedding column's vectors in the set's table."""

    # -- sets -----------------------------------------------------------------------------------------------------

    def list_sets(self) -> list[EmbeddingSet]:
        with self._transaction() as cursor:
            cursor.execute(f"SELECT {_SET_COLUMNS} FROM embedding_sets ORDER BY id")
            return [self._row_to_set(row) for row in cursor.fetchall()]

    def _create_set(self, ref: ModelRef, dimensions: int, fingerprint: str, status: EmbeddingSetStatus) -> EmbeddingSet:
        with self._transaction() as cursor:
            set_id = self._insert_set_row(cursor, ref, dimensions, fingerprint, status)
            embedding_set = EmbeddingSet(
                id=set_id, ref=ref, dimensions=dimensions, status=status, fingerprint=fingerprint
            )
            self._create_vector_table(cursor, embedding_set)
        return self.require_set(ref)

    def _save_status(self, embedding_set: EmbeddingSet) -> None:
        with self._transaction() as cursor:
            cursor.execute(
                self._sql(
                    "UPDATE embedding_sets SET status = ?, error = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?"
                ),
                (embedding_set.status.value, embedding_set.error, embedding_set.id),
            )

    def _drop_set(self, embedding_set: EmbeddingSet) -> None:
        with self._transaction() as cursor:
            # DML first: SQLite only opens the transaction at a data change, and DDL before it would autocommit.
            cursor.execute(self._sql("DELETE FROM embedding_set_chunks WHERE set_id = ?"), (embedding_set.id,))
            self._drop_vector_table(cursor, embedding_set)
            cursor.execute(self._sql("DELETE FROM embedding_sets WHERE id = ?"), (embedding_set.id,))

    # -- chunks ---------------------------------------------------------------------------------------------------

    def enqueue_missing_chunks(self, embedding_set: EmbeddingSet) -> int:
        with self._transaction() as cursor:
            cursor.execute(
                self._sql(
                    "INSERT INTO embedding_set_chunks (set_id, chunk_id, status) SELECT ?, c.id, ? " + _UNTRACKED_CHUNKS
                ),
                (embedding_set.id, ChunkEmbeddingStatus.PENDING.value, embedding_set.id),
            )
            return max(cursor.rowcount, 0)

    def pending_chunks(self, embedding_set: EmbeddingSet, limit: int, max_attempts: int) -> list[ChunkText]:
        with self._transaction() as cursor:
            chunks = self._queued_chunks(cursor, embedding_set, ChunkEmbeddingStatus.PENDING, limit, max_attempts)
            if len(chunks) < limit:
                chunks += self._queued_chunks(
                    cursor, embedding_set, ChunkEmbeddingStatus.FAILED, limit - len(chunks), max_attempts
                )
            return chunks

    def _queued_chunks(
        self, cursor: Any, embedding_set: EmbeddingSet, status: ChunkEmbeddingStatus, limit: int, max_attempts: int
    ) -> list[ChunkText]:
        # The inner page is read in the order of idx_embedding_set_chunks_queue: no scan or sort of the whole queue.
        cursor.execute(
            self._sql(
                """
                SELECT c.id, c.content
                FROM (
                    SELECT chunk_id, attempts FROM embedding_set_chunks
                    WHERE set_id = ? AND status = ? AND attempts < ?
                    ORDER BY attempts, chunk_id
                    LIMIT ?
                ) s JOIN chunks c ON c.id = s.chunk_id
                ORDER BY s.attempts, s.chunk_id
                """
            ),
            (embedding_set.id, status.value, max_attempts, limit),
        )
        return [ChunkText(chunk_id=row[0], content=row[1]) for row in cursor.fetchall()]

    def progress(self, embedding_set: EmbeddingSet) -> EmbeddingSetProgress:
        with self._transaction() as cursor:
            cursor.execute(
                self._sql("SELECT status, COUNT(*) FROM embedding_set_chunks WHERE set_id = ? GROUP BY status"),
                (embedding_set.id,),
            )
            counts = {row[0]: int(row[1]) for row in cursor.fetchall()}
            cursor.execute(self._sql("SELECT COUNT(*) " + _UNTRACKED_CHUNKS), (embedding_set.id,))
            untracked = int(cursor.fetchone()[0])
        by_status = {status: counts.get(status.value, 0) for status in ChunkEmbeddingStatus}
        return EmbeddingSetProgress(
            total=sum(by_status.values()) + untracked,
            embedded=by_status[ChunkEmbeddingStatus.EMBEDDED],
            pending=by_status[ChunkEmbeddingStatus.PENDING] + untracked,
            failed=by_status[ChunkEmbeddingStatus.FAILED],
        )

    def retry_failed_chunks(self, embedding_set: EmbeddingSet) -> int:
        with self._transaction() as cursor:
            cursor.execute(
                self._sql("UPDATE embedding_set_chunks SET attempts = 0 WHERE set_id = ? AND status = ?"),
                (embedding_set.id, ChunkEmbeddingStatus.FAILED.value),
            )
            return max(cursor.rowcount, 0)

    def _store_vectors(
        self,
        embedding_set: EmbeddingSet,
        vectors: Mapping[str, Sequence[float]],
        contents: Mapping[str, str] | None,
    ) -> None:
        with self._transaction() as cursor:
            kept = self._current_chunks(cursor, list(vectors), contents)
            if not kept:
                return
            vectors = {chunk_id: vectors[chunk_id] for chunk_id in kept}
            self._write_vectors(cursor, embedding_set, vectors)
            cursor.executemany(
                self._sql(
                    "INSERT INTO embedding_set_chunks (set_id, chunk_id, status) VALUES (?, ?, ?)" + _UPSERT_STATUS
                ),
                [(embedding_set.id, chunk_id, ChunkEmbeddingStatus.EMBEDDED.value) for chunk_id in vectors],
            )

    def _mark_failed(
        self,
        embedding_set: EmbeddingSet,
        chunk_ids: Sequence[str],
        error: str,
        contents: Mapping[str, str] | None,
    ) -> None:
        with self._transaction() as cursor:
            chunk_ids = self._current_chunks(cursor, chunk_ids, contents)
            if not chunk_ids:
                return
            cursor.executemany(
                self._sql(
                    """
                    INSERT INTO embedding_set_chunks (set_id, chunk_id, status, attempts, error) VALUES (?, ?, ?, 1, ?)
                    ON CONFLICT (set_id, chunk_id) DO UPDATE SET
                        status = excluded.status,
                        attempts = embedding_set_chunks.attempts + 1,
                        error = excluded.error,
                        updated_at = CURRENT_TIMESTAMP
                    """
                ),
                [(embedding_set.id, chunk_id, ChunkEmbeddingStatus.FAILED.value, error) for chunk_id in chunk_ids],
            )

    def _current_chunks(self, cursor: Any, chunk_ids: Sequence[str], contents: Mapping[str, str] | None) -> list[str]:
        """``chunk_ids`` less the chunks deleted or edited since ``contents`` (text by chunk id) was read."""
        if contents is None:
            return list(chunk_ids)
        placeholders = ", ".join("?" * len(chunk_ids))
        cursor.execute(
            self._sql(f"SELECT id, content FROM chunks WHERE id IN ({placeholders})" + self.LOCK_ROWS), list(chunk_ids)
        )
        unchanged = {row[0] for row in cursor.fetchall() if row[1] == contents.get(row[0])}
        return [chunk_id for chunk_id in chunk_ids if chunk_id in unchanged]

    # -- the legacy import's record -------------------------------------------------------------------------------

    def legacy_import_settled(self) -> bool:
        with self._transaction() as cursor:
            cursor.execute(self._sql("SELECT 1 FROM embedding_set_migrations WHERE name = ?"), (_LEGACY_IMPORT,))
            return cursor.fetchone() is not None

    def settle_legacy_import(self, ref: ModelRef | None) -> None:
        with self._transaction() as cursor:
            cursor.execute(
                self._sql(
                    "INSERT INTO embedding_set_migrations (name, provider_id, model_id) VALUES (?, ?, ?) "
                    "ON CONFLICT (name) DO NOTHING"
                ),
                (_LEGACY_IMPORT, ref.provider_id if ref else None, ref.model_id if ref else None),
            )

    def _import_legacy_vectors(self, embedding_set: EmbeddingSet) -> int:
        with self._transaction() as cursor:
            self._copy_legacy_vectors(cursor, embedding_set)
            cursor.execute(
                self._sql(
                    f"""
                    INSERT INTO embedding_set_chunks (set_id, chunk_id, status)
                    SELECT ?, chunk_id, ? FROM {self.vector_table(embedding_set)} WHERE true
                    """
                    + _UPSERT_STATUS
                ),
                (embedding_set.id, ChunkEmbeddingStatus.EMBEDDED.value),
            )
            return max(cursor.rowcount, 0)

    # -- rows -----------------------------------------------------------------------------------------------------

    @staticmethod
    def _row_to_set(row: Sequence[Any]) -> EmbeddingSet:
        return EmbeddingSet(
            id=int(row[0]),
            ref=ModelRef(row[1], row[2]),
            dimensions=int(row[3]),
            status=EmbeddingSetStatus(row[4]),
            error=row[5],
            created_at=coerce_utc_datetime(row[6]),
            updated_at=coerce_utc_datetime(row[7]),
            fingerprint=row[8],
        )
