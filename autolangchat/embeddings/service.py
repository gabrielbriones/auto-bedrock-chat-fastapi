"""The embedding-set lifecycle as one service: migrate, reconcile, build, report and drop.

Used by the plugin at startup (in the background, never blocking it), by the admin API and by the ``kb`` CLI (to
pre-build sets before a deploy). Only one runner builds at a time: the store's build lock is a PostgreSQL advisory
lock shared by every replica, or a lock file next to a SQLite database.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from ..db.embedding_set_base import BaseEmbeddingSetStore
from ..exceptions import ConfigurationError, EmbeddingSetBusyError, EmbeddingSetInUseError
from ..providers.base import EmbeddingModelProfile, ModelRef
from .build import BuildProgress, BuildSettings, EmbeddingSetBuilder, run_in_thread
from .client import EmbeddingClient
from .configuration import ConfiguredEmbeddingModels
from .migration import LegacyEmbeddingImporter
from .reconciliation import BuildTarget, EmbeddingSetReconciler
from .sets import EmbeddingSet, EmbeddingSetProgress, EmbeddingSetStatus

logger = logging.getLogger(__name__)

ClientFactory = Callable[[EmbeddingModelProfile], EmbeddingClient]

# Statuses a set can be dropped in without ``force``: nothing searches or builds it.
DROPPABLE_STATUSES = frozenset({EmbeddingSetStatus.ORPHANED, EmbeddingSetStatus.FAILED})


@dataclass(frozen=True)
class EmbeddingSetReport:
    """One set as the admin API and the CLI show it; ``build`` is the live progress while it is being built."""

    embedding_set: EmbeddingSet
    progress: EmbeddingSetProgress
    configured: bool
    primary: bool
    build: BuildProgress | None = None


class EmbeddingSetService:
    def __init__(
        self,
        store: BaseEmbeddingSetStore,
        configured: ConfiguredEmbeddingModels,
        client_factory: ClientFactory,
        settings: BuildSettings | None = None,
    ):
        self._store = store
        self._configured = configured
        self._client_factory = client_factory
        self._settings = settings or BuildSettings()
        self._builder: EmbeddingSetBuilder | None = None
        self._running = False

    @classmethod
    def from_config(cls, config: Any, kb_store: Any) -> EmbeddingSetService:
        """For a ``ChatConfig`` and its knowledge-base store."""
        from ..providers.registry import get_provider_registry

        registry = get_provider_registry(config)
        return cls(
            kb_store.embedding_sets,
            ConfiguredEmbeddingModels.from_config(config),
            lambda profile: registry.build_embeddings(profile.ref),
            BuildSettings.from_config(config),
        )

    @property
    def running(self) -> bool:
        """Whether this process is synchronizing the sets now."""
        return self._running

    async def synchronize(self) -> list[EmbeddingSet] | None:
        """Migrate the original embeddings, reconcile, and build every configured set that needs it.

        Returns the built sets, or ``None`` when another runner holds the build lock or the configuration is
        unusable (logged). A set whose build fails does not stop the others.
        """
        async with self._build_lock() as acquired:
            if not acquired:
                logger.info("Embedding sets: another process is building them; skipping")
                return None
            self._running = True
            try:
                targets = await self._prepare()
                if targets is None:
                    return None
                return [built for target in targets if (built := await self._build(target)) is not None]
            finally:
                self._running = False
                self._builder = None

    @asynccontextmanager
    async def _build_lock(self) -> AsyncIterator[bool]:
        """The store's build lock, taken and released off the event loop (it may wait on the database)."""
        lock = self._store.build_lock()
        try:
            acquired = await run_in_thread(lock.__enter__)
        except asyncio.CancelledError:
            # run_in_thread let __enter__ finish: release what it may have taken.
            lock.__exit__(None, None, None)
            raise
        try:
            yield acquired
        finally:
            await run_in_thread(lock.__exit__, None, None, None)

    def all_ready(self) -> bool:
        """Whether every configured model has a ready set with every chunk embedded."""
        try:
            configured = {profile.ref for profile in self._configured.profiles()}
        except ConfigurationError:
            return False
        ready = {
            embedding_set.ref
            for embedding_set in self._store.list_sets()
            if embedding_set.status is EmbeddingSetStatus.READY and self._store.progress(embedding_set).complete
        }
        return configured <= ready

    async def _prepare(self) -> list[BuildTarget] | None:
        try:
            profiles = self._configured.profiles()
            primary = self._configured.primary
        except ConfigurationError as exc:
            logger.error("Embedding sets not synchronized: %s", exc)
            return None
        await run_in_thread(LegacyEmbeddingImporter(self._store, primary).run)
        return await run_in_thread(EmbeddingSetReconciler(self._store, profiles).apply)

    async def _build(self, target: BuildTarget) -> EmbeddingSet | None:
        embedding_set = target.embedding_set
        try:
            client = self._client_factory(target.profile)
        except ConfigurationError as exc:
            logger.error("Embedding set '%s' cannot be built: %s", embedding_set.ref, exc)
            return await run_in_thread(self._store.update_status, embedding_set, EmbeddingSetStatus.FAILED, str(exc))
        except Exception as exc:
            # SDK errors (e.g. credential discovery) may carry sensitive text: keep only the error type.
            error = f"Could not create the embeddings client ({type(exc).__name__})"
            logger.error("Embedding set '%s' cannot be built: %s", embedding_set.ref, error)
            return await run_in_thread(self._store.update_status, embedding_set, EmbeddingSetStatus.FAILED, error)
        self._builder = EmbeddingSetBuilder(self._store, client, self._settings)
        try:
            return await self._builder.build(embedding_set)
        except asyncio.CancelledError:
            logger.info("Embedding set '%s': build interrupted; the next start resumes it", embedding_set.ref)
            raise
        except Exception:
            logger.exception("Embedding set '%s': build failed unexpectedly", embedding_set.ref)
            return None

    def reports(self) -> list[EmbeddingSetReport]:
        """Every stored set with its chunk counts, and the live progress of the one being built."""
        try:
            configured = {profile.ref for profile in self._configured.profiles()}
            primary: ModelRef | None = self._configured.primary.ref
        except ConfigurationError:
            configured, primary = set(), None
        building = self._builder.progress if self._builder is not None else None
        return [
            EmbeddingSetReport(
                embedding_set=embedding_set,
                progress=self._store.progress(embedding_set),
                configured=embedding_set.ref in configured,
                primary=embedding_set.ref == primary,
                build=building if building is not None and building.ref == embedding_set.ref else None,
            )
            for embedding_set in self._store.list_sets()
        ]

    def drop(self, ref: ModelRef, *, force: bool = False) -> EmbeddingSet:
        """Delete the set of ``ref`` with its vectors; only an orphaned or failed one unless ``force``."""
        with self._store.build_lock() as acquired:
            if not acquired:
                raise EmbeddingSetBusyError("Embedding sets are being built; try again when the build is done")
            embedding_set = self._store.require_set(ref)
            if not force and embedding_set.status not in DROPPABLE_STATUSES:
                raise EmbeddingSetInUseError(
                    f"Embedding set '{ref}' is {embedding_set.status.value}; only orphaned or failed sets are dropped "
                    "without forcing it"
                )
            self._store.drop_set(embedding_set)
        logger.warning(
            "Embedding set '%s' dropped (%s, %d dimensions)", ref, embedding_set.status.value, embedding_set.dimensions
        )
        return embedding_set
