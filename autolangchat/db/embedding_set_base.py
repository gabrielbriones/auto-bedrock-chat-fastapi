"""Abstract storage of a knowledge base's embedding sets (see :mod:`autolangchat.embeddings.sets`).

A store shares its knowledge base's database: get it from
:attr:`~autolangchat.db.kb_base.BaseKBStore.embedding_sets`. The public methods here enforce the domain rules
(lifecycle transitions, one set per model, vector widths); backends implement the ``_``-prefixed primitives.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager

from ..embeddings.sets import ChunkText, EmbeddingSet, EmbeddingSetProgress, EmbeddingSetStatus, profile_fingerprint
from ..exceptions import (
    EmbeddingDimensionError,
    EmbeddingSetError,
    EmbeddingSetExistsError,
    EmbeddingSetNotFoundError,
)
from ..providers.base import EmbeddingModelProfile, ModelRef

# Error texts come from providers and can be long; the stored copy is for operators, not a full trace.
MAX_ERROR_LENGTH = 2000


def _clip_error(error: str | None) -> str | None:
    return error[:MAX_ERROR_LENGTH] if error else error


class BaseEmbeddingSetStore(ABC):
    """Embedding sets, their vectors and the per-chunk embedding status of each."""

    # -- sets -----------------------------------------------------------------------------------------------------

    @abstractmethod
    def list_sets(self) -> list[EmbeddingSet]:
        """Every set, oldest first."""

    def get_set(self, ref: ModelRef) -> EmbeddingSet | None:
        return next((embedding_set for embedding_set in self.list_sets() if embedding_set.ref == ref), None)

    def require_set(self, ref: ModelRef) -> EmbeddingSet:
        embedding_set = self.get_set(ref)
        if embedding_set is None:
            raise EmbeddingSetNotFoundError(f"No embedding set for '{ref}'")
        return embedding_set

    def create_set(
        self, profile: EmbeddingModelProfile, status: EmbeddingSetStatus = EmbeddingSetStatus.BUILDING
    ) -> EmbeddingSet:
        """A new, empty set for ``profile``'s model; at most one set exists per model."""
        if self.get_set(profile.ref) is not None:
            raise EmbeddingSetExistsError(f"An embedding set for '{profile.ref}' already exists")
        return self._create_set(profile.ref, profile.dimensions, profile_fingerprint(profile), status)

    def update_status(
        self, embedding_set: EmbeddingSet, status: EmbeddingSetStatus, error: str | None = None
    ) -> EmbeddingSet:
        """Move ``embedding_set`` to ``status``, checked against its stored status (another runner may have moved it)."""
        updated = self.require_set(embedding_set.ref).transition_to(status, _clip_error(error))
        self._save_status(updated)
        return self.require_set(updated.ref)

    def drop_set(self, embedding_set: EmbeddingSet) -> None:
        """Delete the set with its vectors and chunk statuses. Only an explicit admin action should call this."""
        self._drop_set(self.require_set(embedding_set.ref))

    # -- chunks ---------------------------------------------------------------------------------------------------

    def store_vectors(
        self,
        embedding_set: EmbeddingSet,
        vectors: Mapping[str, Sequence[float]],
        contents: Mapping[str, str] | None = None,
    ) -> None:
        """Save the vectors of chunks (by chunk id) and mark those chunks embedded, in one transaction.

        With ``contents`` (the embedded text by chunk id), a vector whose chunk was deleted or changed since is
        discarded.
        """
        for chunk_id, vector in vectors.items():
            if len(vector) != embedding_set.dimensions:
                raise EmbeddingDimensionError(
                    f"Chunk '{chunk_id}' has a {len(vector)}-dimensional vector; "
                    f"set '{embedding_set.ref}' holds {embedding_set.dimensions}-dimensional vectors"
                )
        if vectors:
            self._store_vectors(embedding_set, vectors, contents)

    def mark_failed(
        self,
        embedding_set: EmbeddingSet,
        chunk_ids: Sequence[str],
        error: str,
        contents: Mapping[str, str] | None = None,
    ) -> None:
        """Record a failed attempt for each chunk; :meth:`pending_chunks` retries it until ``max_attempts``.

        With ``contents``, as in :meth:`store_vectors`, a chunk deleted or changed since is skipped.
        """
        if chunk_ids:
            self._mark_failed(embedding_set, chunk_ids, _clip_error(error) or "", contents)

    @abstractmethod
    def enqueue_missing_chunks(self, embedding_set: EmbeddingSet) -> int:
        """Mark every knowledge-base chunk the set does not track yet as pending; return how many were added."""

    @abstractmethod
    def pending_chunks(self, embedding_set: EmbeddingSet, limit: int, max_attempts: int) -> list[ChunkText]:
        """Up to ``limit`` chunks to embed: pending ones, then failed ones with fewer than ``max_attempts`` attempts."""

    @abstractmethod
    def progress(self, embedding_set: EmbeddingSet) -> EmbeddingSetProgress:
        """Chunk counts of the set by embedding status."""

    @abstractmethod
    def retry_failed_chunks(self, embedding_set: EmbeddingSet) -> int:
        """Give every failed chunk a fresh attempt budget (a new build retries them); return how many."""

    @abstractmethod
    def build_lock(self) -> AbstractContextManager[bool]:
        """Whether this process may build sets: ``True`` inside the block for exactly one runner at a time
        (across replicas sharing the database where the backend allows it), ``False`` for every other."""

    # -- the single embedding column that predates sets ----------------------------------------------------------

    @abstractmethod
    def legacy_dimensions(self) -> int | None:
        """Width of the knowledge base's original embedding column, or ``None`` when there is none."""

    def legacy_vector_count(self) -> int:
        """How many chunks have a vector in the original embedding column."""
        return 0 if self.legacy_dimensions() is None else self._count_legacy_vectors()

    def import_legacy_vectors(self, embedding_set: EmbeddingSet) -> int:
        """Copy the original column's vectors into ``embedding_set`` and mark those chunks embedded.

        The caller vouches that the set's model produced those vectors; only their width can be checked here.
        """
        legacy = self.legacy_dimensions()
        if legacy != embedding_set.dimensions:
            raise EmbeddingSetError(
                f"The existing embeddings are {legacy}-dimensional; set '{embedding_set.ref}' holds "
                f"{embedding_set.dimensions}-dimensional vectors"
            )
        return self._import_legacy_vectors(embedding_set)

    @abstractmethod
    def legacy_import_settled(self) -> bool:
        """Whether the one-time import of the original column was done or declined (recorded apart from the sets)."""

    @abstractmethod
    def settle_legacy_import(self, ref: ModelRef | None) -> None:
        """Record the import as done, into the set of ``ref`` (``None``: declined); a later call changes nothing."""

    # -- backend primitives ---------------------------------------------------------------------------------------

    @abstractmethod
    def _count_legacy_vectors(self) -> int:
        """How many chunks have a vector in the original embedding column, which exists."""

    @abstractmethod
    def _create_set(self, ref: ModelRef, dimensions: int, fingerprint: str, status: EmbeddingSetStatus) -> EmbeddingSet:
        """Store a new set and create its (empty) vector storage."""

    @abstractmethod
    def _save_status(self, embedding_set: EmbeddingSet) -> None:
        """Persist the set's status and error."""

    @abstractmethod
    def _drop_set(self, embedding_set: EmbeddingSet) -> None:
        """Delete the set, its vector storage and its chunk statuses."""

    @abstractmethod
    def _store_vectors(
        self,
        embedding_set: EmbeddingSet,
        vectors: Mapping[str, Sequence[float]],
        contents: Mapping[str, str] | None,
    ) -> None:
        """Insert or replace vectors and mark their chunks embedded, atomically (see :meth:`store_vectors`)."""

    @abstractmethod
    def _mark_failed(
        self,
        embedding_set: EmbeddingSet,
        chunk_ids: Sequence[str],
        error: str,
        contents: Mapping[str, str] | None,
    ) -> None:
        """Mark chunks failed, counting one more attempt each (see :meth:`mark_failed`)."""

    @abstractmethod
    def _import_legacy_vectors(self, embedding_set: EmbeddingSet) -> int:
        """Copy the original column's vectors into the set and mark those chunks embedded; return how many."""
