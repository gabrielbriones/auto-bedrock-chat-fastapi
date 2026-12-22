"""PostgreSQL + pgvector embedding-set store; shares :class:`~autolangchat.db.kb_postgres.PgVectorKBStore`'s pool."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..embeddings.sets import EmbeddingSet, EmbeddingSetStatus
from ..providers.base import ModelRef
from .embedding_set_sql import SqlEmbeddingSetStore

logger = logging.getLogger(__name__)

_SCHEMA = Path(__file__).resolve().parent / "sql" / "embedding_set_schema.sql"

# pgvector's HNSW index covers up to 2000 dimensions as ``vector`` and 4000 as ``halfvec`` (half precision).
HNSW_MAX_VECTOR_DIMENSIONS = 2000
HNSW_MAX_HALFVEC_DIMENSIONS = 4000

# Session-level advisory lock held by the one replica that builds a knowledge base's sets; the key is this namespace
# hashed with the knowledge base's ``embedding_sets`` table, so knowledge bases in other schemas do not contend.
BUILD_LOCK_NAMESPACE = "autolangchat.embedding_sets.build"
# Transaction-level advisory lock that serializes the schema creation of concurrently starting replicas.
SCHEMA_LOCK_KEY = 0x6B625F7365747301

_UPSERT_VECTOR = "ON CONFLICT (chunk_id) DO UPDATE SET embedding = EXCLUDED.embedding"


def vector_literal(vector: Sequence[float]) -> str:
    """``vector`` in pgvector's text form, ``[0.1,0.2,...]``."""
    return "[" + ",".join(str(float(value)) for value in vector) + "]"


def indexed_expression(dimensions: int) -> str | None:
    """The expression a set's HNSW index covers (searches must order by the same one); ``None``: not indexable."""
    if dimensions <= HNSW_MAX_VECTOR_DIMENSIONS:
        return "embedding"
    if dimensions <= HNSW_MAX_HALFVEC_DIMENSIONS:
        return f"(embedding::halfvec({int(dimensions)}))"
    return None


class PgVectorEmbeddingSetStore(SqlEmbeddingSetStore):
    """Sets on the knowledge base's connection pool.

    Each set's vectors are a table with a ``vector(n)`` column and an HNSW cosine index; foreign keys to ``chunks``
    remove a deleted chunk's vector and statuses.
    """

    PARAM = "%s"
    LOCK_ROWS = " FOR SHARE"

    def __init__(self, pool: Any):
        self._pool = pool
        with self._transaction() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", (SCHEMA_LOCK_KEY,))
            cursor.execute(_SCHEMA.read_text())

    @contextmanager
    def _transaction(self) -> Iterator[Any]:
        with self._pool.connection() as conn:
            with conn.cursor() as cursor:
                yield cursor
            conn.commit()

    @contextmanager
    def build_lock(self) -> Iterator[bool]:
        """A PostgreSQL advisory lock, so one replica builds while the others skip.

        The lock belongs to a session, held for the whole block on its own connection: the builds inside it need
        the pool's connections, which may be a single one.
        """
        import psycopg

        with psycopg.connect(self._pool.conninfo, autocommit=True) as conn:
            key = conn.execute(
                "SELECT hashtextextended(%s || to_regclass('embedding_sets')::oid::text, 0)", (BUILD_LOCK_NAMESPACE,)
            ).fetchone()[0]
            acquired = bool(conn.execute("SELECT pg_try_advisory_lock(%s)", (key,)).fetchone()[0])
            try:
                yield acquired
            finally:
                if acquired:
                    conn.execute("SELECT pg_advisory_unlock(%s)", (key,))

    def _insert_set_row(
        self, cursor: Any, ref: ModelRef, dimensions: int, fingerprint: str, status: EmbeddingSetStatus
    ) -> int:
        cursor.execute(
            "INSERT INTO embedding_sets (provider_id, model_id, dimensions, fingerprint, status) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (ref.provider_id, ref.model_id, dimensions, fingerprint, status.value),
        )
        return int(cursor.fetchone()[0])

    def _create_vector_table(self, cursor: Any, embedding_set: EmbeddingSet) -> None:
        table = self.vector_table(embedding_set)
        dimensions = int(embedding_set.dimensions)
        cursor.execute(
            f"CREATE TABLE IF NOT EXISTS {table} ("
            "chunk_id TEXT PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE, "
            f"embedding vector({dimensions}) NOT NULL)"
        )
        expression = indexed_expression(dimensions)
        if expression is None:
            logger.warning(
                "Embedding set '%s' has %d dimensions, more than pgvector can index (%d): searches scan every vector",
                embedding_set.ref,
                dimensions,
                HNSW_MAX_HALFVEC_DIMENSIONS,
            )
            return
        operators = "vector_cosine_ops" if expression == "embedding" else "halfvec_cosine_ops"
        cursor.execute(f"CREATE INDEX IF NOT EXISTS {table}_hnsw ON {table} USING hnsw ({expression} {operators})")

    def _drop_vector_table(self, cursor: Any, embedding_set: EmbeddingSet) -> None:
        cursor.execute(f"DROP TABLE IF EXISTS {self.vector_table(embedding_set)}")

    def _write_vectors(self, cursor: Any, embedding_set: EmbeddingSet, vectors: Mapping[str, Sequence[float]]) -> None:
        cursor.executemany(
            f"INSERT INTO {self.vector_table(embedding_set)} (chunk_id, embedding) VALUES (%s, %s::vector) "
            + _UPSERT_VECTOR,
            [(chunk_id, vector_literal(vector)) for chunk_id, vector in vectors.items()],
        )

    def legacy_dimensions(self) -> int | None:
        with self._transaction() as cursor:
            # A vector column's type modifier is its width.
            cursor.execute(
                "SELECT atttypmod FROM pg_attribute "
                "WHERE attrelid = to_regclass('chunks') AND attname = 'embedding' AND NOT attisdropped"
            )
            row = cursor.fetchone()
        return int(row[0]) if row and row[0] and row[0] > 0 else None

    def _count_legacy_vectors(self) -> int:
        with self._transaction() as cursor:
            cursor.execute("SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL")
            return int(cursor.fetchone()[0])

    def _copy_legacy_vectors(self, cursor: Any, embedding_set: EmbeddingSet) -> None:
        cursor.execute(
            f"INSERT INTO {self.vector_table(embedding_set)} (chunk_id, embedding) "
            "SELECT id, embedding FROM chunks WHERE embedding IS NOT NULL "
            # Ingestion stores an all-zero vector when embedding a chunk failed: leave those to be re-embedded.
            "AND vector_norm(embedding) > 0 " + _UPSERT_VECTOR
        )
