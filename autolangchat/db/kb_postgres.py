"""
PostgreSQL + pgvector KB Store.

This module provides the :class:`PgVectorKBStore` implementation of
:class:`~autolangchat.kb_store_base.BaseKBStore`, backed by
PostgreSQL with the ``pgvector`` extension for cosine-similarity search
and PostgreSQL's built-in full-text search (``tsvector`` / ``ts_rank``)
for BM25-style keyword matching.

Install the optional dependencies::

    pip install autolangchat[postgres]
"""

from __future__ import annotations

import functools
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..exceptions import KBDocumentNotFoundError
from ..models import KBDocument, KBDocumentListFilters
from .kb_base import BaseKBStore
from .kb_source_types import chunk_counts_sql, coerce_utc_datetime, source_groups_cte_sql

logger = logging.getLogger(__name__)

_SQL_DIR = Path(__file__).resolve().parent / "sql"

# ---------------------------------------------------------------------------
# Lazy-check for the optional ``psycopg`` dependency so that callers get a
# clear error instead of a confusing ImportError deep inside init.
# ---------------------------------------------------------------------------

_MISSING_DEPS_MSG = (
    "The 'pgvector' KB backend requires the optional PostgreSQL packages. "
    "Install them with:  pip install autolangchat[postgres]"
)


def _import_psycopg():
    """Return (psycopg, ConnectionPool, register_vector) or raise ImportError."""
    try:
        import psycopg
        from pgvector.psycopg import register_vector
        from psycopg_pool import ConnectionPool

        return psycopg, ConnectionPool, register_vector
    except ImportError as exc:
        raise ImportError(_MISSING_DEPS_MSG) from exc


class PgVectorKBStore(BaseKBStore):
    """PostgreSQL + pgvector knowledge-base store.

    Parameters
    ----------
    connection_url:
        A ``libpq``-style connection URL, e.g.
        ``postgresql://user:pass@host:5432/dbname``.
    pool_size:
        Maximum number of connections kept in the pool (default ``5``).
    embedding_dimensions:
        Width of the ``vector`` column.  Must match the embedding model
        output (default ``1536`` — Amazon Titan Embed Text v1).
    """

    def __init__(
        self,
        connection_url: str,
        pool_size: int = 5,
        embedding_dimensions: int = 1536,
    ):
        psycopg, ConnectionPool, register_vector = _import_psycopg()

        self._embedding_dimensions = embedding_dimensions
        self._connection_url = connection_url

        # Create a thread-safe connection pool.
        self._pool: Any = ConnectionPool(
            conninfo=connection_url,
            min_size=1,
            max_size=pool_size,
            open=True,
            kwargs={"autocommit": False},
        )

        # Register pgvector types on every new connection inside the pool.
        self._register_vector = register_vector

        try:
            self._init_schema()
        except Exception:
            # Close the pool so its background reconnect thread does not
            # outlive this failed __init__ and block process shutdown.
            try:
                self._pool.close(timeout=2)
            except Exception:
                pass
            self._pool = None
            raise

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _get_conn(self):
        """Borrow a connection from the pool (context-manager)."""
        return self._pool.connection()

    def _register_on(self, conn):
        """Register pgvector type on *conn* (idempotent)."""
        self._register_vector(conn)

    @functools.cached_property
    def embedding_sets(self):
        from .embedding_set_postgres import PgVectorEmbeddingSetStore

        return PgVectorEmbeddingSetStore(self._pool)

    # ------------------------------------------------------------------
    # Schema bootstrap
    # ------------------------------------------------------------------

    def _init_schema(self):
        """Create extensions, tables, and indexes if they don't exist."""
        schema_sql = (_SQL_DIR / "kb_schema.sql").read_text().format(embedding_dimensions=self._embedding_dimensions)

        with self._get_conn() as conn:
            with conn.cursor() as cur:
                # pgvector extension — must be created BEFORE registering the type
                cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
            self._register_on(conn)
            with conn.cursor() as cur:
                cur.execute(schema_sql)
            conn.commit()

        logger.info("PgVectorKBStore schema initialized (dimensions=%d)", self._embedding_dimensions)

    # ------------------------------------------------------------------
    # Document operations
    # ------------------------------------------------------------------

    def add_document(
        self,
        doc_id: str,
        content: str,
        title: Optional[str] = None,
        source: Optional[str] = None,
        source_url: Optional[str] = None,
        topic: Optional[str] = None,
        date_published: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        meta_json = json.dumps(metadata) if metadata else None
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO documents
                        (id, content, title, source, source_url, topic, date_published, metadata)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO UPDATE SET
                        content        = EXCLUDED.content,
                        title          = EXCLUDED.title,
                        source         = EXCLUDED.source,
                        source_url     = EXCLUDED.source_url,
                        topic          = EXCLUDED.topic,
                        date_published = EXCLUDED.date_published,
                        metadata       = EXCLUDED.metadata
                    """,
                    (doc_id, content, title, source, source_url, topic, date_published, meta_json),
                )
            conn.commit()

    def get_document(self, doc_id: str) -> Optional[Dict[str, Any]]:
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, content, title, source, source_url, topic,
                           date_published, metadata, created_at,
                           credibility_score, removal_flagged
                    FROM documents WHERE id = %s
                    """,
                    (doc_id,),
                )
                row = cur.fetchone()
                if not row:
                    return None
                return {
                    "id": row[0],
                    "content": row[1],
                    "title": row[2],
                    "source": row[3],
                    "source_url": row[4],
                    "topic": row[5],
                    "date_published": row[6],
                    "metadata": json.loads(row[7]) if row[7] else {},
                    "created_at": str(row[8]) if row[8] else None,
                    "credibility_score": float(row[9]) if row[9] is not None else 1.0,
                    "removal_flagged": bool(row[10]) if row[10] is not None else False,
                }

    def delete_document(self, doc_id: str) -> int:
        """Delete a document and all its chunks. Returns the chunk count deleted."""
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                # Delete chunks first (FK constraint)
                cur.execute("DELETE FROM chunks WHERE document_id = %s", (doc_id,))
                chunks_deleted = cur.rowcount
                cur.execute("DELETE FROM documents WHERE id = %s", (doc_id,))
            conn.commit()
            return chunks_deleted

    def list_sources(self, source_type: Optional[str] = None, limit: int = 50, offset: int = 0) -> List[Dict[str, Any]]:
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                filter_clause = "WHERE matches_filter = 1 " if source_type is not None else ""
                cur.execute(
                    source_groups_cte_sql("postgres")
                    + "SELECT source, source_type, document_count, last_created_at "
                    + "FROM source_groups "
                    + filter_clause
                    + "ORDER BY source LIMIT %s OFFSET %s",
                    (source_type, limit, offset),
                )
                page = cur.fetchall()
                sources = [row[0] for row in page]
                chunk_counts: Dict[str, int] = {}
                if sources:
                    cur.execute(chunk_counts_sql("postgres", name_count=len(sources)), tuple(sources))
                    chunk_counts = {row[0]: row[1] for row in cur.fetchall()}
                return [
                    {
                        "source": row[0],
                        "source_type": row[1],
                        "document_count": row[2],
                        "chunk_count": chunk_counts.get(row[0], 0),
                        "last_created_at": coerce_utc_datetime(row[3]),
                    }
                    for row in page
                ]

    def count_sources(self, source_type: Optional[str] = None) -> int:
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                filter_clause = " WHERE matches_filter = 1" if source_type is not None else ""
                cur.execute(
                    source_groups_cte_sql("postgres") + "SELECT COUNT(*) FROM source_groups" + filter_clause,
                    (source_type,),
                )
                return int(cur.fetchone()[0])

    def list_topics(self) -> List[Dict[str, Any]]:
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT topic, COUNT(*) AS count
                    FROM documents
                    WHERE topic IS NOT NULL
                    GROUP BY topic
                    ORDER BY count DESC
                    """
                )
                return [{"topic": row[0], "count": row[1]} for row in cur.fetchall()]

    # ------------------------------------------------------------------
    # Chunk / embedding operations
    # ------------------------------------------------------------------

    def add_chunk(
        self,
        chunk_id: str,
        document_id: str,
        content: str,
        embedding: List[float],
        chunk_index: int,
        start_char: Optional[int] = None,
        end_char: Optional[int] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        meta_json = json.dumps(metadata) if metadata else None
        # Convert to a string pgvector can parse: '[0.1,0.2,…]'
        emb_str = "[" + ",".join(str(v) for v in embedding) + "]"

        with self._get_conn() as conn:
            self._register_on(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO chunks
                        (id, document_id, content, chunk_index, start_char, end_char,
                         metadata, embedding)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s::vector)
                    ON CONFLICT (id) DO UPDATE SET
                        document_id = EXCLUDED.document_id,
                        content     = EXCLUDED.content,
                        chunk_index = EXCLUDED.chunk_index,
                        start_char  = EXCLUDED.start_char,
                        end_char    = EXCLUDED.end_char,
                        metadata    = EXCLUDED.metadata,
                        embedding   = EXCLUDED.embedding
                    """,
                    (chunk_id, document_id, content, chunk_index, start_char, end_char, meta_json, emb_str),
                )
            conn.commit()

    # ------------------------------------------------------------------
    # Search operations
    # ------------------------------------------------------------------

    def _build_filter_clause(self, filters: Optional[Dict[str, Any]]) -> tuple[str, list]:
        """Return (WHERE fragment, params) for common document-level filters."""
        if not filters:
            return "", []
        clauses: list[str] = []
        params: list[Any] = []
        if filters.get("source"):
            clauses.append("d.source = %s")
            params.append(filters["source"])
        if filters.get("topic"):
            clauses.append("d.topic = %s")
            params.append(filters["topic"])
        if filters.get("date_after"):
            clauses.append("d.date_published >= %s")
            params.append(filters["date_after"])
        if filters.get("date_before"):
            clauses.append("d.date_published <= %s")
            params.append(filters["date_before"])
        fragment = " AND ".join(clauses)
        if fragment:
            fragment = " AND " + fragment
        return fragment, params

    def semantic_search(
        self,
        query_embedding: List[float],
        limit: int = 3,
        min_score: float = 0.0,
        filters: Optional[Dict[str, Any]] = None,
        exclude_flagged: bool = True,
    ) -> List[Dict[str, Any]]:
        filter_sql, filter_params = self._build_filter_clause(filters)
        emb_str = "[" + ",".join(str(v) for v in query_embedding) + "]"
        flagged_sql = " AND d.removal_flagged = false" if exclude_flagged else ""

        sql = f"""
            SELECT
                c.id            AS chunk_id,
                c.content,
                c.chunk_index,
                d.id            AS document_id,
                d.title,
                d.source,
                d.source_url,
                d.topic,
                d.date_published,
                d.metadata      AS doc_metadata,
                (c.embedding <=> %s::vector) AS distance,
                d.credibility_score,
                d.removal_flagged
            FROM chunks c
            JOIN documents d ON c.document_id = d.id
            WHERE c.embedding IS NOT NULL
            {filter_sql}{flagged_sql}
            ORDER BY distance ASC
            LIMIT %s
        """

        params: list[Any] = [emb_str, *filter_params, limit]

        with self._get_conn() as conn:
            self._register_on(conn)
            with conn.cursor() as cur:
                cur.execute(sql, params)
                rows = cur.fetchall()

        results: list[Dict[str, Any]] = []
        for row in rows:
            # credibility_score at row[11]; weight applied unconditionally.
            similarity = (1.0 - row[10]) * float(row[11])
            if similarity < min_score:
                continue
            results.append(
                {
                    "chunk_id": row[0],
                    "content": row[1],
                    "chunk_index": row[2],
                    "document_id": row[3],
                    "title": row[4],
                    "source": row[5],
                    "source_url": row[6],
                    "topic": row[7],
                    "date_published": row[8],
                    "metadata": json.loads(row[9]) if row[9] else {},
                    "similarity_score": round(similarity, 4),
                }
            )
        # Re-sort by credibility-weighted similarity (SQL ordered by raw distance).
        results.sort(key=lambda r: r["similarity_score"], reverse=True)
        return results

    def keyword_search(
        self,
        query: str,
        limit: int = 3,
        filters: Optional[Dict[str, Any]] = None,
        exclude_flagged: bool = True,
    ) -> List[Dict[str, Any]]:
        filter_sql, filter_params = self._build_filter_clause(filters)
        flagged_sql = " AND d.removal_flagged = false" if exclude_flagged else ""

        sql = f"""
            SELECT
                c.id            AS chunk_id,
                c.content,
                c.chunk_index,
                d.id            AS document_id,
                d.title,
                d.source,
                d.source_url,
                d.topic,
                d.date_published,
                d.metadata      AS doc_metadata,
                ts_rank(c.content_tsv, plainto_tsquery('english', %s)) AS rank
            FROM chunks c
            JOIN documents d ON c.document_id = d.id
            WHERE c.content_tsv @@ plainto_tsquery('english', %s)
            {filter_sql}{flagged_sql}
            ORDER BY rank DESC
            LIMIT %s
        """

        params: list[Any] = [query, query, *filter_params, limit]

        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                rows = cur.fetchall()

        results: list[Dict[str, Any]] = []
        for row in rows:
            raw_rank = row[10]
            normalized = min(1.0, raw_rank / 10.0)
            results.append(
                {
                    "chunk_id": row[0],
                    "content": row[1],
                    "chunk_index": row[2],
                    "document_id": row[3],
                    "title": row[4],
                    "source": row[5],
                    "source_url": row[6],
                    "topic": row[7],
                    "date_published": row[8],
                    "metadata": json.loads(row[9]) if row[9] else {},
                    "keyword_score": round(normalized, 4),
                }
            )
        return results

    def hybrid_search(
        self,
        query: str,
        query_embedding: List[float],
        limit: int = 3,
        min_score: float = 0.0,
        filters: Optional[Dict[str, Any]] = None,
        semantic_weight: float = 0.7,
        keyword_weight: float = 0.3,
        exclude_flagged: bool = True,
    ) -> List[Dict[str, Any]]:
        candidate_limit = limit * 3

        semantic_results = self.semantic_search(
            query_embedding=query_embedding,
            limit=candidate_limit,
            min_score=0.0,
            filters=filters,
            exclude_flagged=exclude_flagged,
        )
        bm25_results = self.keyword_search(
            query=query,
            limit=candidate_limit,
            filters=filters,
            exclude_flagged=exclude_flagged,
        )

        combined: Dict[str, Dict[str, Any]] = {}

        for r in semantic_results:
            cid = r["chunk_id"]
            combined[cid] = r.copy()
            combined[cid]["semantic_score"] = r["similarity_score"]
            combined[cid]["keyword_score"] = 0.0

        for r in bm25_results:
            cid = r["chunk_id"]
            if cid in combined:
                combined[cid]["keyword_score"] = r["keyword_score"]
            else:
                combined[cid] = r.copy()
                combined[cid]["semantic_score"] = 0.0
                combined[cid]["keyword_score"] = r["keyword_score"]

        hybrid: list[Dict[str, Any]] = []
        for data in combined.values():
            sem = data.get("semantic_score", 0.0)
            kw = data.get("keyword_score", 0.0)
            score = semantic_weight * sem + keyword_weight * kw
            if score < min_score:
                continue
            data["similarity_score"] = round(score, 4)
            data["hybrid_score"] = round(score, 4)
            data["semantic_component"] = round(sem, 4)
            data["keyword_component"] = round(kw, 4)
            hybrid.append(data)

        hybrid.sort(key=lambda x: x["hybrid_score"], reverse=True)
        return hybrid[:limit]

    # ------------------------------------------------------------------
    # Admin operations
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_document(row, chunk_count: Optional[int] = None) -> KBDocument:
        """Convert a SELECT row (id, content, title, source, source_url, topic,
        date_published, metadata, created_at, credibility_score,
        removal_flagged[, chunk_count]) into a KBDocument.
        """
        metadata = json.loads(row[7]) if row[7] else {}
        raw_tags = metadata.get("tags") if isinstance(metadata, dict) else None
        tags = list(raw_tags) if isinstance(raw_tags, list) else []
        return KBDocument(
            id=row[0],
            content=row[1],
            title=row[2],
            source=row[3],
            source_url=row[4],
            topic=row[5],
            date_published=row[6],
            metadata=metadata,
            tags=tags,
            chunk_count=chunk_count,
            created_at=row[8],
            credibility_score=float(row[9]) if row[9] is not None else 1.0,
            removal_flagged=bool(row[10]) if row[10] is not None else False,
        )

    @staticmethod
    def _build_list_where(filters: Optional[KBDocumentListFilters]) -> tuple[str, list]:
        """Build the WHERE clause + params for list/count_documents."""
        if filters is None:
            return "", []

        clauses: List[str] = []
        params: List[Any] = []

        if filters.source is not None:
            clauses.append("d.source = %s")
            params.append(filters.source)
        if filters.topic is not None:
            clauses.append("d.topic = %s")
            params.append(filters.topic)
        if filters.tags:
            # ``metadata`` is stored as TEXT (JSON). Cast to JSONB at filter
            # time so we can use the ?| (overlap) operator on the tags
            # array. Each value must be text → use jsonb_array_elements_text.
            # Case-insensitive: compare LOWER(stored tag) against
            # LOWER(each supplied tag) so e.g. "Perf" matches "perf".
            placeholders = ",".join("LOWER(%s)" for _ in filters.tags)
            clauses.append(
                "EXISTS (SELECT 1 FROM jsonb_array_elements_text("
                "(d.metadata::jsonb -> 'tags')) AS t(value) "
                f"WHERE LOWER(t.value) IN ({placeholders}))"
            )
            params.extend(filters.tags)
        if filters.date_from is not None:
            # ``date_published`` is stored as an ISO-style string (typically
            # date-only ``YYYY-MM-DD``). Compare against a date-only prefix
            # so lexicographic ordering matches calendar ordering for both
            # date-only and full-datetime stored values.
            clauses.append("d.date_published >= %s")
            params.append(filters.date_from.strftime("%Y-%m-%d"))
        if filters.date_to is not None:
            clauses.append("d.date_published < %s")
            params.append(filters.date_to.strftime("%Y-%m-%d"))
        if filters.removal_flagged is not None:
            clauses.append("d.removal_flagged = %s")
            params.append(filters.removal_flagged)

        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        return where, params

    def list_documents(
        self,
        filters: Optional[KBDocumentListFilters] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> List[KBDocument]:
        where, params = self._build_list_where(filters)
        sql = f"""
            SELECT d.id, d.content, d.title, d.source, d.source_url, d.topic,
                   d.date_published, d.metadata, d.created_at,
                   d.credibility_score, d.removal_flagged,
                   COALESCE(cc.chunk_count, 0) AS chunk_count
            FROM documents d
            LEFT JOIN (
                SELECT document_id, COUNT(*) AS chunk_count
                FROM chunks
                GROUP BY document_id
            ) cc ON cc.document_id = d.id
            {where}
            ORDER BY d.created_at DESC, d.id ASC
            LIMIT %s OFFSET %s
        """
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params + [int(limit), int(offset)])
                rows = cur.fetchall()
        out: List[KBDocument] = []
        for row in rows:
            # row layout: (id, content, title, source, source_url, topic,
            #              date_published, metadata, created_at,
            #              credibility_score, removal_flagged, chunk_count)
            created_at = str(row[8]) if row[8] else None
            base_row = (row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7], created_at, row[9], row[10])
            out.append(self._row_to_document(base_row, chunk_count=int(row[11])))
        return out

    def count_documents(
        self,
        filters: Optional[KBDocumentListFilters] = None,
    ) -> int:
        where, params = self._build_list_where(filters)
        sql = f"SELECT COUNT(*) FROM documents d {where}"
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return int(cur.fetchone()[0])

    def list_document_ids(
        self,
        filters: Optional[KBDocumentListFilters] = None,
        limit: int = 200,
        offset: int = 0,
    ) -> List[str]:
        where, params = self._build_list_where(filters)
        sql = f"""
            SELECT d.id FROM documents d
            {where}
            ORDER BY d.created_at DESC, d.id ASC
            LIMIT %s OFFSET %s
        """
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params + [int(limit), int(offset)])
                return [row[0] for row in cur.fetchall()]

    def update_document(
        self,
        doc_id: str,
        *,
        content: Optional[str] = None,
        title: Optional[str] = None,
        source: Optional[str] = None,
        source_url: Optional[str] = None,
        topic: Optional[str] = None,
        date_published: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        tags: Optional[List[str]] = None,
    ) -> KBDocument:
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, content, title, source, source_url, topic,
                           date_published, metadata, created_at,
                           credibility_score, removal_flagged
                    FROM documents
                    WHERE id = %s
                    FOR UPDATE
                    """,
                    (doc_id,),
                )
                row = cur.fetchone()
                if row is None:
                    conn.rollback()
                    raise KBDocumentNotFoundError(f"kb document {doc_id} not found")

                existing_metadata: Dict[str, Any] = json.loads(row[7]) if row[7] else {}

                new_content = row[1] if content is None else content
                new_title = row[2] if title is None else title
                new_source = row[3] if source is None else source
                new_source_url = row[4] if source_url is None else source_url
                new_topic = row[5] if topic is None else topic
                new_date_published = row[6] if date_published is None else date_published

                if metadata is None:
                    new_metadata: Dict[str, Any] = dict(existing_metadata)
                else:
                    new_metadata = dict(metadata)

                if tags is None:
                    if "tags" not in new_metadata and isinstance(existing_metadata.get("tags"), list):
                        new_metadata["tags"] = list(existing_metadata["tags"])
                else:
                    new_metadata["tags"] = KBDocument._normalize_tags(list(tags))

                content_changed = content is not None and content != row[1]
                if content_changed:
                    cur.execute("DELETE FROM chunks WHERE document_id = %s", (doc_id,))

                cur.execute(
                    """
                    UPDATE documents
                    SET content = %s, title = %s, source = %s, source_url = %s,
                        topic = %s, date_published = %s, metadata = %s
                    WHERE id = %s
                    """,
                    (
                        new_content,
                        new_title,
                        new_source,
                        new_source_url,
                        new_topic,
                        new_date_published,
                        json.dumps(new_metadata) if new_metadata else None,
                        doc_id,
                    ),
                )

                if content_changed:
                    chunk_count = 0
                else:
                    cur.execute(
                        "SELECT COUNT(*) FROM chunks WHERE document_id = %s",
                        (doc_id,),
                    )
                    chunk_count = int(cur.fetchone()[0])

            conn.commit()

        created_at = str(row[8]) if row[8] else None
        updated_row = (
            doc_id,
            new_content,
            new_title,
            new_source,
            new_source_url,
            new_topic,
            new_date_published,
            json.dumps(new_metadata) if new_metadata else None,
            created_at,
            row[9],  # credibility_score
            row[10],  # removal_flagged
        )
        return self._row_to_document(updated_row, chunk_count=chunk_count)

    # ------------------------------------------------------------------
    # Lifecycle / stats
    # ------------------------------------------------------------------

    def get_stats(self) -> Dict[str, Any]:
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM documents")
                doc_count = cur.fetchone()[0]
                cur.execute("SELECT COUNT(*) FROM chunks")
                chunk_count = cur.fetchone()[0]
                cur.execute("SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL")
                vector_count = cur.fetchone()[0]

        return {
            "documents": doc_count,
            "chunks": chunk_count,
            "vectors": vector_count,
        }

    def adjust_credibility(self, doc_ids: list[str], delta: float, threshold: float) -> int:
        """Adjust credibility scores for a set of source='feedback' documents."""
        if not doc_ids:
            return 0
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                if delta < 0:
                    cur.execute(
                        """
                        UPDATE documents
                        SET
                            credibility_score = GREATEST(0.0, LEAST(1.0, COALESCE(credibility_score, 1.0) + %s)),
                            removal_flagged   = CASE
                                WHEN GREATEST(0.0, LEAST(1.0, COALESCE(credibility_score, 1.0) + %s)) <= %s
                                THEN true
                                ELSE removal_flagged
                            END
                        WHERE id = ANY(%s) AND source = 'feedback'
                        """,
                        (delta, delta, threshold, doc_ids),
                    )
                else:
                    cur.execute(
                        """
                        UPDATE documents
                        SET credibility_score = GREATEST(0.0, LEAST(1.0, COALESCE(credibility_score, 1.0) + %s))
                        WHERE id = ANY(%s) AND source = 'feedback'
                        """,
                        (delta, doc_ids),
                    )
                updated = cur.rowcount
            conn.commit()
        return updated

    def apply_credibility_decay(self, decay_rate: float, threshold: float) -> tuple[int, int]:
        """Decay credibility scores for source='feedback' documents.

        Uses a single CTE UPDATE for efficiency.
        """
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    WITH updated AS (
                        UPDATE documents
                        SET
                            credibility_score = GREATEST(0.0, credibility_score - %s),
                            removal_flagged    = (GREATEST(0.0, credibility_score - %s) <= %s)
                        WHERE source = 'feedback' AND removal_flagged = false
                        RETURNING removal_flagged
                    )
                    SELECT
                        COUNT(*)                                        AS total_updated,
                        COUNT(*) FILTER (WHERE removal_flagged = true)  AS newly_flagged
                    FROM updated
                    """,
                    (decay_rate, decay_rate, threshold),
                )
                row = cur.fetchone()
            conn.commit()
        return int(row[0]), int(row[1])

    def reset_credibility(self, doc_id: str) -> KBDocument:
        """Reset credibility_score to 1.0 and removal_flagged to false."""
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE documents
                    SET credibility_score = 1.0, removal_flagged = false
                    WHERE id = %s
                    RETURNING id, content, title, source, source_url, topic,
                              date_published, metadata, created_at,
                              credibility_score, removal_flagged
                    """,
                    (doc_id,),
                )
                row = cur.fetchone()
                if row is None:
                    conn.rollback()
                    raise KBDocumentNotFoundError(f"kb document {doc_id} not found")
            conn.commit()
        created_at = str(row[8]) if row[8] else None
        return self._row_to_document(
            (row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7], created_at, row[9], row[10])
        )

    def close(self) -> None:
        """Close the connection pool."""
        if self._pool is not None:
            self._pool.close(timeout=5)
            self._pool = None
