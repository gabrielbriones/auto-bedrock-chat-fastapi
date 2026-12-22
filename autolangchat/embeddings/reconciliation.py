"""Startup reconciliation: compare the configured embedding models with the stored embedding sets.

A new model gets a set to build. A set whose model left the configuration is ``orphaned`` and kept (deletion is an
explicit admin action, which protects against configuration typos and replicas with different configurations); it
is revived if its model comes back. A set whose model changed width or preprocessing settings conflicts with the
configuration: it is marked ``failed`` and is never built until an admin drops it. Every other configured set is
caught up (chunks added since its last build are embedded), and a failed one is retried.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

from ..db.embedding_set_base import BaseEmbeddingSetStore
from ..providers.base import EmbeddingModelProfile
from .sets import EmbeddingSet, EmbeddingSetStatus

logger = logging.getLogger(__name__)


class ReconciliationAction(str, Enum):
    CREATE = "create"
    CATCH_UP = "catch_up"
    RETRY = "retry"
    REVIVE = "revive"
    ORPHAN = "orphan"
    CONFLICT = "conflict"

    @property
    def builds(self) -> bool:
        """Whether the set is built after the step."""
        return self in _BUILDING_ACTIONS


_BUILDING_ACTIONS = frozenset(
    {
        ReconciliationAction.CREATE,
        ReconciliationAction.CATCH_UP,
        ReconciliationAction.RETRY,
        ReconciliationAction.REVIVE,
    }
)


@dataclass(frozen=True)
class ReconciliationStep:
    """What happens to one model or set. ``profile`` is ``None`` for an orphan, ``embedding_set`` for a new model."""

    action: ReconciliationAction
    profile: EmbeddingModelProfile | None = None
    embedding_set: EmbeddingSet | None = None


@dataclass(frozen=True)
class BuildTarget:
    """A set to build and the profile to embed with."""

    embedding_set: EmbeddingSet
    profile: EmbeddingModelProfile


class EmbeddingSetReconciler:
    """Plans and applies the steps that align the stored sets with ``profiles`` (the configured models)."""

    def __init__(self, store: BaseEmbeddingSetStore, profiles: Sequence[EmbeddingModelProfile]):
        self._store = store
        self._profiles = list(profiles)

    def plan(self) -> list[ReconciliationStep]:
        """The steps, without changing anything: configured models first (in configuration order), then orphans."""
        existing = {embedding_set.ref: embedding_set for embedding_set in self._store.list_sets()}
        steps = [self._step_for(profile, existing.pop(profile.ref, None)) for profile in self._profiles]
        steps.extend(
            ReconciliationStep(ReconciliationAction.ORPHAN, embedding_set=embedding_set)
            for embedding_set in existing.values()
            if embedding_set.status is not EmbeddingSetStatus.ORPHANED
        )
        return steps

    def apply(self, steps: Sequence[ReconciliationStep] | None = None) -> list[BuildTarget]:
        """Carry out ``steps`` (default: :meth:`plan`) and return the sets to build, in order.

        A step that fails (e.g. a set wider than the database can store) is logged and skipped: the other models
        still build, and the model left without a ready set keeps the readiness check false.
        """
        targets: list[BuildTarget] = []
        for step in self.plan() if steps is None else steps:
            try:
                embedding_set = self._apply(step)
            except Exception:
                ref = step.profile.ref if step.profile is not None else step.embedding_set.ref
                logger.exception(
                    "Embedding set '%s': %s failed; continuing with the other models", ref, step.action.value
                )
                continue
            if step.action.builds and step.profile is not None:
                targets.append(BuildTarget(embedding_set, step.profile))
        return targets

    @staticmethod
    def _step_for(profile: EmbeddingModelProfile, embedding_set: EmbeddingSet | None) -> ReconciliationStep:
        if embedding_set is None:
            return ReconciliationStep(ReconciliationAction.CREATE, profile)
        if not embedding_set.matches(profile):
            return ReconciliationStep(ReconciliationAction.CONFLICT, profile, embedding_set)
        action = {
            EmbeddingSetStatus.ORPHANED: ReconciliationAction.REVIVE,
            EmbeddingSetStatus.FAILED: ReconciliationAction.RETRY,
        }.get(embedding_set.status, ReconciliationAction.CATCH_UP)
        return ReconciliationStep(action, profile, embedding_set)

    def _apply(self, step: ReconciliationStep) -> EmbeddingSet:
        action, profile, embedding_set = step.action, step.profile, step.embedding_set
        if action is ReconciliationAction.CREATE:
            assert profile is not None
            logger.info(
                "Embedding set '%s': new model, building %d-dimensional vectors", profile.ref, profile.dimensions
            )
            return self._store.create_set(profile)
        assert embedding_set is not None
        if action is ReconciliationAction.CATCH_UP:
            return embedding_set
        if action in (ReconciliationAction.RETRY, ReconciliationAction.REVIVE):
            logger.info("Embedding set '%s': %s, building", embedding_set.ref, action.value)
            return self._store.update_status(embedding_set, EmbeddingSetStatus.BUILDING)
        if action is ReconciliationAction.ORPHAN:
            logger.warning(
                "Embedding set '%s' is no longer configured: marked orphaned and kept; it is deleted only by an "
                "admin (`kb embedding-sets drop`)",
                embedding_set.ref,
            )
            return self._store.update_status(embedding_set, EmbeddingSetStatus.ORPHANED)
        assert profile is not None
        if profile.dimensions != embedding_set.dimensions:
            error = (
                f"The configuration says {profile.dimensions} dimensions but the set holds "
                f"{embedding_set.dimensions}: drop the set to rebuild it"
            )
        else:
            error = (
                "The embedding settings (document_prefix, max_input_tokens, request_dimensions) changed since the set "
                "was built: drop the set to rebuild it"
            )
        logger.error("Embedding set '%s': %s", embedding_set.ref, error)
        if embedding_set.status is EmbeddingSetStatus.ORPHANED:
            return embedding_set
        return self._store.update_status(embedding_set, EmbeddingSetStatus.FAILED, error)
