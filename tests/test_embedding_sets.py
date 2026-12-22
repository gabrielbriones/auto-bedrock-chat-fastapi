"""XMGPLAT-12428 -- embedding sets: lifecycle, storage (SQLite + sqlite-vec, PostgreSQL + pgvector) and the
migration of the original embedding column.

The PostgreSQL cases run when ``AUTOCHAT_TEST_POSTGRES_URL`` names a database with the ``vector`` extension
available; each test works in a schema of its own and drops it afterwards.
"""

from __future__ import annotations

import logging
import os
import uuid
from urllib.parse import quote

import pytest

from autolangchat.db.embedding_set_base import MAX_ERROR_LENGTH
from autolangchat.db.embedding_set_sql import SqlEmbeddingSetStore
from autolangchat.db.kb_sqlite import SQLiteKBStore
from autolangchat.embeddings import ChunkEmbeddingStatus, EmbeddingSet, EmbeddingSetProgress, EmbeddingSetStatus
from autolangchat.embeddings.migration import LegacyEmbeddingImporter
from autolangchat.embeddings.sets import profile_fingerprint
from autolangchat.exceptions import (
    EmbeddingDimensionError,
    EmbeddingSetError,
    EmbeddingSetExistsError,
    EmbeddingSetNotFoundError,
    InvalidEmbeddingSetTransitionError,
)
from autolangchat.providers import EmbeddingModelProfile, ModelRef

PG_URL = os.environ.get("AUTOCHAT_TEST_POSTGRES_URL")
PG_LEGACY_DIMENSIONS = 4

Status = EmbeddingSetStatus
SMALL = EmbeddingModelProfile(ModelRef("local", "small"), 3)


def _set(status: Status) -> EmbeddingSet:
    return EmbeddingSet(id=1, ref=SMALL.ref, dimensions=3, status=status, fingerprint=profile_fingerprint(SMALL))


class TestLifecycle:
    @pytest.mark.parametrize(
        "source, target",
        [
            (Status.BUILDING, Status.READY),
            (Status.BUILDING, Status.DEGRADED),
            (Status.BUILDING, Status.FAILED),
            (Status.READY, Status.ORPHANED),
            (Status.DEGRADED, Status.READY),
            (Status.FAILED, Status.BUILDING),
            (Status.ORPHANED, Status.BUILDING),
            (Status.READY, Status.READY),
        ],
    )
    def test_allowed(self, source, target):
        assert _set(source).transition_to(target, "why").status is target

    @pytest.mark.parametrize(
        "source, target",
        [
            (Status.FAILED, Status.DEGRADED),
            (Status.FAILED, Status.READY),
            (Status.ORPHANED, Status.READY),
            (Status.ORPHANED, Status.DEGRADED),
        ],
    )
    def test_denied(self, source, target):
        with pytest.raises(InvalidEmbeddingSetTransitionError, match=f"from {source.value} to {target.value}"):
            _set(source).transition_to(target)

    def test_only_ready_and_degraded_sets_are_searchable(self):
        assert {status for status in Status if _set(status).searchable} == {Status.READY, Status.DEGRADED}

    def test_a_set_matches_its_model_width_and_preprocessing_only(self):
        embedding_set = _set(Status.READY)
        assert embedding_set.matches(SMALL)
        assert embedding_set.matches(EmbeddingModelProfile(SMALL.ref, 3, query_prefix="query: ", batch_size=64))
        assert not embedding_set.matches(EmbeddingModelProfile(SMALL.ref, 4))
        assert not embedding_set.matches(EmbeddingModelProfile(ModelRef("local", "other"), 3))
        assert not embedding_set.matches(EmbeddingModelProfile(SMALL.ref, 3, document_prefix="passage: "))
        assert not embedding_set.matches(EmbeddingModelProfile(SMALL.ref, 3, max_input_tokens=128))

    def test_progress(self):
        assert EmbeddingSetProgress(total=4, embedded=3, pending=1, failed=0).fraction_embedded == 0.75
        assert not EmbeddingSetProgress(total=1, embedded=0, pending=0, failed=1).complete
        assert EmbeddingSetProgress(total=0, embedded=0, pending=0, failed=0).complete


# -- storage --------------------------------------------------------------------------------------------------------


def _sqlite_kb(tmp_path):
    return SQLiteKBStore(str(tmp_path / "kb.db"))


def _postgres_kb():
    import psycopg

    from autolangchat.db.kb_postgres import PgVectorKBStore

    schema = f"test_embedding_sets_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(PG_URL, autocommit=True) as conn:
        # In public, so knowledge bases in different test schemas all see the vector type.
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector SCHEMA public")
        conn.execute(f"CREATE SCHEMA {schema}")
    separator = "&" if "?" in PG_URL else "?"
    url = f"{PG_URL}{separator}options={quote(f'-csearch_path={schema},public')}"
    kb = PgVectorKBStore(url, pool_size=2, embedding_dimensions=PG_LEGACY_DIMENSIONS)

    def cleanup():
        kb.close()
        with psycopg.connect(PG_URL, autocommit=True) as conn:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")

    return kb, cleanup


@pytest.fixture(params=["sqlite", "postgres"])
def kb(request, tmp_path):
    if request.param == "sqlite":
        store = _sqlite_kb(tmp_path)
        yield store
        store.close()
        return
    if not PG_URL:
        pytest.skip("set AUTOCHAT_TEST_POSTGRES_URL to run against PostgreSQL + pgvector")
    store, cleanup = _postgres_kb()
    yield store
    cleanup()


def _execute(kb, sql: str, params: tuple = ()) -> list[tuple]:
    if isinstance(kb, SQLiteKBStore):
        cursor = kb.conn.execute(sql, params)
        rows = cursor.fetchall()
        kb.conn.commit()
        return rows
    with kb._get_conn() as conn:
        cursor = conn.execute(sql.replace("?", "%s"), params)
        rows = cursor.fetchall() if cursor.description else []
        conn.commit()
        return rows


def _seed(kb, legacy: int, bare: int = 0) -> list[str]:
    """Chunks with a vector in the original column (``legacy``) and without one (``bare``); returns their ids."""
    width = kb.embedding_sets.legacy_dimensions()
    kb.add_document("doc", "content")
    ids = [f"c{i}" for i in range(legacy + bare)]
    for index, chunk_id in enumerate(ids[:legacy]):
        kb.add_chunk(chunk_id, "doc", f"text {index}", [0.1 * (index + 1)] * width, index)
    for index, chunk_id in enumerate(ids[legacy:], start=legacy):
        _execute(
            kb,
            "INSERT INTO chunks (id, document_id, content, chunk_index) VALUES (?, ?, ?, ?)",
            (chunk_id, "doc", f"text {index}", index),
        )
    return ids


def _vector_count(kb, embedding_set: EmbeddingSet) -> int:
    return _execute(kb, f"SELECT COUNT(*) FROM {SqlEmbeddingSetStore.vector_table(embedding_set)}")[0][0]


def _table_exists(kb, table: str) -> bool:
    if isinstance(kb, SQLiteKBStore):
        return bool(_execute(kb, "SELECT 1 FROM sqlite_master WHERE name = ?", (table,)))
    return _execute(kb, "SELECT to_regclass(current_schema() || '.' || ?)", (table,))[0][0] is not None


class TestSetRegistry:
    def test_create_list_and_get(self, kb):
        store = kb.embedding_sets
        created = store.create_set(SMALL)
        assert (created.ref, created.dimensions, created.status) == (SMALL.ref, 3, Status.BUILDING)
        assert created.created_at is not None and created.created_at.tzinfo is not None
        other = store.create_set(EmbeddingModelProfile(ModelRef("bedrock", "titan"), 8), Status.READY)
        assert [s.ref for s in store.list_sets()] == [SMALL.ref, other.ref]
        assert store.get_set(other.ref).status is Status.READY
        assert store.get_set(ModelRef("x", "y")) is None
        with pytest.raises(EmbeddingSetNotFoundError):
            store.require_set(ModelRef("x", "y"))

    def test_one_set_per_model(self, kb):
        kb.embedding_sets.create_set(SMALL)
        with pytest.raises(EmbeddingSetExistsError):
            kb.embedding_sets.create_set(EmbeddingModelProfile(SMALL.ref, 5))

    def test_status_changes_follow_the_lifecycle_of_the_stored_set(self, kb):
        store = kb.embedding_sets
        stale = store.create_set(SMALL)
        store.update_status(stale, Status.READY)
        failed = store.update_status(stale, Status.DEGRADED, "x" * (MAX_ERROR_LENGTH + 10))
        assert failed.status is Status.DEGRADED and len(failed.error) == MAX_ERROR_LENGTH
        assert store.update_status(failed, Status.READY).error is None
        store.update_status(stale, Status.ORPHANED)
        with pytest.raises(InvalidEmbeddingSetTransitionError):
            store.update_status(stale, Status.READY)  # stored status is orphaned, whatever the stale copy says

    def test_the_build_lock_admits_one_runner(self, kb):
        store = kb.embedding_sets
        with store.build_lock() as first:
            with store.build_lock() as second:
                assert (first, second) == (True, False)
        with store.build_lock() as again:
            assert again

    def test_the_sqlite_build_lock_is_shared_by_every_store_of_the_database(self, kb, tmp_path):
        if not isinstance(kb, SQLiteKBStore):
            pytest.skip("SQLite only: PostgreSQL uses an advisory lock")
        other = SQLiteKBStore(str(tmp_path / "kb.db"))  # e.g. the kb CLI next to a running app
        try:
            with kb.embedding_sets.build_lock() as first:
                with other.embedding_sets.build_lock() as second:
                    assert (first, second) == (True, False)
            with other.embedding_sets.build_lock() as again:
                assert again
        finally:
            other.close()

    def test_postgres_knowledge_bases_in_other_schemas_do_not_share_the_build_lock(self, kb):
        if isinstance(kb, SQLiteKBStore):
            pytest.skip("PostgreSQL only")
        other, cleanup = _postgres_kb()
        try:
            with kb.embedding_sets.build_lock() as first, other.embedding_sets.build_lock() as second:
                assert (first, second) == (True, True)
        finally:
            cleanup()

    def test_drop_removes_vectors_statuses_and_table(self, kb):
        _seed(kb, legacy=0, bare=2)
        store = kb.embedding_sets
        embedding_set = store.create_set(SMALL)
        store.store_vectors(embedding_set, {"c0": [1.0, 0.0, 0.0]})
        store.enqueue_missing_chunks(embedding_set)
        store.drop_set(embedding_set)
        assert store.list_sets() == []
        assert _execute(kb, "SELECT COUNT(*) FROM embedding_set_chunks")[0][0] == 0
        recreated = store.create_set(SMALL)
        assert recreated.id != embedding_set.id  # ids, and so table names, are never reused
        assert not _table_exists(kb, SqlEmbeddingSetStore.vector_table(embedding_set))


class TestChunks:
    def test_enqueue_is_idempotent(self, kb):
        _seed(kb, legacy=0, bare=3)
        store = kb.embedding_sets
        embedding_set = store.create_set(SMALL)
        assert store.progress(embedding_set) == EmbeddingSetProgress(total=3, embedded=0, pending=3, failed=0)
        assert store.enqueue_missing_chunks(embedding_set) == 3
        assert store.enqueue_missing_chunks(embedding_set) == 0
        assert store.progress(embedding_set) == EmbeddingSetProgress(total=3, embedded=0, pending=3, failed=0)

    def test_failed_chunks_are_retried_up_to_max_attempts(self, kb):
        _seed(kb, legacy=0, bare=3)
        store = kb.embedding_sets
        embedding_set = store.create_set(SMALL)
        store.enqueue_missing_chunks(embedding_set)
        store.mark_failed(embedding_set, ["c0", "c1"], "throttled")
        store.mark_failed(embedding_set, ["c0"], "throttled again")
        pending = store.pending_chunks(embedding_set, limit=10, max_attempts=2)
        assert [chunk.chunk_id for chunk in pending] == ["c2", "c1"]  # pending first, then the fewest attempts
        assert pending[0].content == "text 2"
        assert [c.chunk_id for c in store.pending_chunks(embedding_set, limit=3, max_attempts=5)] == ["c2", "c1", "c0"]
        assert store.progress(embedding_set).failed == 2
        assert store.retry_failed_chunks(embedding_set) == 2
        assert len(store.pending_chunks(embedding_set, limit=10, max_attempts=1)) == 3

    def test_stored_vectors_mark_chunks_embedded(self, kb):
        _seed(kb, legacy=0, bare=2)
        store = kb.embedding_sets
        embedding_set = store.create_set(SMALL)
        store.enqueue_missing_chunks(embedding_set)
        store.mark_failed(embedding_set, ["c0"], "boom")
        store.store_vectors(embedding_set, {"c0": [1.0, 0.0, 0.0], "c1": [0.0, 1.0, 0.0]})
        store.store_vectors(embedding_set, {"c1": [0.0, 0.0, 1.0]})  # replacing a vector is allowed
        assert store.progress(embedding_set) == EmbeddingSetProgress(total=2, embedded=2, pending=0, failed=0)
        assert _vector_count(kb, embedding_set) == 2
        row = _execute(kb, "SELECT attempts, error FROM embedding_set_chunks WHERE chunk_id = 'c0'")[0]
        assert tuple(row) == (0, None)

    def test_vectors_of_the_wrong_width_are_rejected(self, kb):
        _seed(kb, legacy=0, bare=1)
        embedding_set = kb.embedding_sets.create_set(SMALL)
        with pytest.raises(EmbeddingDimensionError, match="'c0' has a 2-dimensional vector"):
            kb.embedding_sets.store_vectors(embedding_set, {"c0": [1.0, 0.0]})

    def test_results_for_chunks_deleted_or_edited_meanwhile_are_discarded(self, kb):
        _seed(kb, legacy=0, bare=3)
        store = kb.embedding_sets
        embedding_set = store.create_set(SMALL)
        store.enqueue_missing_chunks(embedding_set)
        embedded = {chunk.chunk_id: chunk.content for chunk in store.pending_chunks(embedding_set, 10, 3)}
        _execute(kb, "UPDATE chunks SET content = 'edited' WHERE id = 'c1'")
        _execute(kb, "DELETE FROM chunks WHERE id = 'c2'")
        vectors = {chunk_id: [1.0, 0.0, 0.0] for chunk_id in embedded}
        store.store_vectors(embedding_set, vectors, embedded)
        store.mark_failed(embedding_set, ["c1", "c2"], "boom", embedded)
        assert store.progress(embedding_set) == EmbeddingSetProgress(total=2, embedded=1, pending=1, failed=0)
        assert _vector_count(kb, embedding_set) == 1
        assert [(c.chunk_id, c.content) for c in store.pending_chunks(embedding_set, 10, 3)] == [("c1", "edited")]

    def test_deleting_a_document_removes_its_vectors_and_statuses(self, kb):
        _seed(kb, legacy=0, bare=2)
        store = kb.embedding_sets
        embedding_set = store.create_set(SMALL)
        store.store_vectors(embedding_set, {"c0": [1.0, 0.0, 0.0], "c1": [0.0, 1.0, 0.0]})
        kb.delete_document("doc")
        assert store.progress(embedding_set).total == 0
        assert _vector_count(kb, embedding_set) == 0

    def test_editing_content_drops_the_old_chunks_from_every_set(self, kb):
        _seed(kb, legacy=0, bare=1)
        store = kb.embedding_sets
        embedding_set = store.create_set(SMALL)
        store.store_vectors(embedding_set, {"c0": [1.0, 0.0, 0.0]})
        kb.update_document("doc", content="new content")
        assert store.progress(embedding_set).total == 0 and _vector_count(kb, embedding_set) == 0

    def test_status_values_are_the_domain_values(self, kb):
        _seed(kb, legacy=0, bare=1)
        embedding_set = kb.embedding_sets.create_set(SMALL)
        kb.embedding_sets.enqueue_missing_chunks(embedding_set)
        assert _execute(kb, "SELECT status FROM embedding_set_chunks")[0][0] == ChunkEmbeddingStatus.PENDING.value


class TestLegacyImport:
    @staticmethod
    def _primary(kb) -> EmbeddingModelProfile:
        return EmbeddingModelProfile(
            ModelRef("bedrock", "amazon.titan-embed-text-v1"), kb.embedding_sets.legacy_dimensions()
        )

    def test_complete_import_makes_a_ready_set(self, kb):
        _seed(kb, legacy=3)
        store = kb.embedding_sets
        imported = LegacyEmbeddingImporter(store, self._primary(kb)).run()
        assert imported.status is Status.READY
        assert store.progress(imported) == EmbeddingSetProgress(total=3, embedded=3, pending=0, failed=0)
        assert _vector_count(kb, imported) == 3

    def test_chunks_without_a_vector_stay_pending_and_the_set_building(self, kb):
        _seed(kb, legacy=2, bare=1)
        imported = LegacyEmbeddingImporter(kb.embedding_sets, self._primary(kb)).run()
        assert imported.status is Status.BUILDING
        assert [c.chunk_id for c in kb.embedding_sets.pending_chunks(imported, 10, 3)] == ["c2"]

    def test_zero_vectors_of_failed_embeddings_are_not_imported(self, kb):
        _seed(kb, legacy=1)
        kb.add_chunk("zero", "doc", "failed text", [0.0] * kb.embedding_sets.legacy_dimensions(), 9)
        imported = LegacyEmbeddingImporter(kb.embedding_sets, self._primary(kb)).run()
        assert imported.status is Status.BUILDING
        assert [c.chunk_id for c in kb.embedding_sets.pending_chunks(imported, 10, 3)] == ["zero"]

    def test_runs_only_once(self, kb):
        _seed(kb, legacy=1)
        importer = LegacyEmbeddingImporter(kb.embedding_sets, self._primary(kb))
        assert importer.run() is not None
        assert importer.run() is None

    def test_dropping_every_set_never_imports_again(self, kb):
        _seed(kb, legacy=1)
        store = kb.embedding_sets
        store.drop_set(LegacyEmbeddingImporter(store, self._primary(kb)).run())
        # The vectors may come from another model by now; the dropped set's model is re-embedded instead.
        assert LegacyEmbeddingImporter(store, self._primary(kb)).run() is None
        assert store.list_sets() == []

    def test_resumes_an_interrupted_import(self, kb):
        _seed(kb, legacy=2)
        store = kb.embedding_sets
        store.create_set(self._primary(kb))  # created, then the process stopped
        assert LegacyEmbeddingImporter(store, self._primary(kb)).run().status is Status.READY

    def test_never_imports_once_other_sets_exist(self, kb):
        _seed(kb, legacy=1)
        kb.embedding_sets.create_set(SMALL)
        assert LegacyEmbeddingImporter(kb.embedding_sets, self._primary(kb)).run() is None

    def test_nothing_to_import_on_an_empty_knowledge_base(self, kb):
        assert LegacyEmbeddingImporter(kb.embedding_sets, self._primary(kb)).run() is None
        assert kb.embedding_sets.list_sets() == []

    def test_vectors_of_another_width_are_not_imported(self, kb, caplog):
        _seed(kb, legacy=1)
        with caplog.at_level(logging.WARNING):
            assert LegacyEmbeddingImporter(kb.embedding_sets, SMALL).run() is None
        assert "Not importing" in caplog.text
        assert kb.embedding_sets.list_sets() == []

    def test_direct_import_checks_the_width(self, kb):
        _seed(kb, legacy=1)
        embedding_set = kb.embedding_sets.create_set(SMALL)
        with pytest.raises(EmbeddingSetError, match="3-dimensional vectors"):
            kb.embedding_sets.import_legacy_vectors(embedding_set)
