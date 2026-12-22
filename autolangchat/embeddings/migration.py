"""Migration of the knowledge base's original single embedding column into the first embedding set."""

from __future__ import annotations

import logging

from ..db.embedding_set_base import BaseEmbeddingSetStore
from ..providers.base import EmbeddingModelProfile
from .sets import EmbeddingSet, EmbeddingSetStatus

logger = logging.getLogger(__name__)


class LegacyEmbeddingImporter:
    """Copies the vectors of the original ``chunks`` embedding column into a set for ``profile``.

    The original column carries no model name, so the importer assumes ``profile`` (``KB_EMBEDDING_MODEL``) produced
    it: do not change that model in the deployment that introduces embedding sets. Only the width is checked.

    It runs once, recorded in the store apart from the sets (so dropping every set never re-runs it): on the first
    synchronization while no set exists, or to finish an import interrupted after its set was created (nothing in it
    embedded yet). Chunks without an original vector stay pending, and the set stays ``building`` until a build
    embeds them; otherwise the set is ``ready`` right away.
    """

    def __init__(self, store: BaseEmbeddingSetStore, profile: EmbeddingModelProfile):
        self._store = store
        self._profile = profile

    def run(self) -> EmbeddingSet | None:
        """The set the vectors went into, or ``None`` when there was nothing to import."""
        if self._store.legacy_import_settled():
            return None
        if not self._applies():
            self._store.settle_legacy_import(None)
            return None
        legacy = self._store.legacy_dimensions()
        if legacy != self._profile.dimensions:
            logger.warning(
                "Not importing the existing %s-dimensional embeddings into the set of '%s' (%d dimensions): they come "
                "from another model, which the set will re-embed",
                legacy,
                self._profile.ref,
                self._profile.dimensions,
            )
            self._store.settle_legacy_import(None)
            return None
        embedding_set = self._store.get_set(self._profile.ref) or self._store.create_set(self._profile)
        imported = self._store.import_legacy_vectors(embedding_set)
        self._store.enqueue_missing_chunks(embedding_set)
        self._store.settle_legacy_import(embedding_set.ref)
        progress = self._store.progress(embedding_set)
        logger.info(
            "Imported %d existing embedding(s) into the set of '%s'; %d chunk(s) left to embed",
            imported,
            embedding_set.ref,
            progress.pending,
        )
        if progress.complete:
            return self._store.update_status(embedding_set, EmbeddingSetStatus.READY)
        return embedding_set

    def _applies(self) -> bool:
        sets = self._store.list_sets()
        interrupted = (
            len(sets) == 1
            and sets[0].ref == self._profile.ref
            and sets[0].status is EmbeddingSetStatus.BUILDING
            and self._store.progress(sets[0]).embedded == 0
        )
        return (not sets or interrupted) and self._store.legacy_vector_count() > 0
