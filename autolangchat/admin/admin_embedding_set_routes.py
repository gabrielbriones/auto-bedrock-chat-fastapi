"""Admin API for the knowledge base's embedding sets: their status and build progress, and explicit deletion.

``GET {prefix}/kb/embedding-sets`` lists every set with its chunk counts and, while it is being built, the live
progress (embedded/total, failures, ETA). ``DELETE {prefix}/kb/embedding-sets/{provider_id}/{model_id}`` deletes a
set and its vectors: only an orphaned or failed one unless ``force=true``, and never while a build runs.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Query
from pydantic import BaseModel, Field

from ..embeddings.build import BuildProgress
from ..embeddings.service import EmbeddingSetReport, EmbeddingSetService
from ..exceptions import AdminAPIError, EmbeddingSetBusyError, EmbeddingSetInUseError, EmbeddingSetNotFoundError
from ..models import ErrorResponse
from ..providers.base import ModelRef
from .admin_errors import ADMIN_COMMON_RESPONSES

audit_logger = logging.getLogger("bedrock.audit")


class EmbeddingSetChunks(BaseModel):
    total: int
    embedded: int
    pending: int
    failed: int


class EmbeddingSetBuild(BaseModel):
    """Live progress of the set being built."""

    embedded: int
    total: int
    failures: int
    elapsed_seconds: float
    eta_seconds: float | None = Field(default=None, description="None until the first chunk is embedded")

    @classmethod
    def from_progress(cls, progress: BuildProgress) -> EmbeddingSetBuild:
        return cls(
            embedded=progress.embedded,
            total=progress.total,
            failures=progress.failures,
            elapsed_seconds=round(progress.elapsed_seconds, 1),
            eta_seconds=None if progress.eta_seconds is None else round(progress.eta_seconds, 1),
        )


class EmbeddingSetResponse(BaseModel):
    provider_id: str
    model_id: str
    dimensions: int
    status: str = Field(..., description="building, ready, degraded, failed or orphaned")
    error: str | None = None
    searchable: bool
    configured: bool = Field(..., description="Whether the model is in the current configuration")
    primary: bool = Field(..., description="Whether this is the set of KB_EMBEDDING_MODEL")
    chunks: EmbeddingSetChunks
    build: EmbeddingSetBuild | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @classmethod
    def from_report(cls, report: EmbeddingSetReport) -> EmbeddingSetResponse:
        embedding_set, progress = report.embedding_set, report.progress
        return cls(
            provider_id=embedding_set.ref.provider_id,
            model_id=embedding_set.ref.model_id,
            dimensions=embedding_set.dimensions,
            status=embedding_set.status.value,
            error=embedding_set.error,
            searchable=embedding_set.searchable,
            configured=report.configured,
            primary=report.primary,
            chunks=EmbeddingSetChunks(**dataclasses.asdict(progress)),
            build=EmbeddingSetBuild.from_progress(report.build) if report.build is not None else None,
            created_at=embedding_set.created_at,
            updated_at=embedding_set.updated_at,
        )


class EmbeddingSetListResponse(BaseModel):
    running: bool = Field(..., description="Whether this process is synchronizing the sets now")
    sets: list[EmbeddingSetResponse]


def register_admin_embedding_set_routes(
    app: FastAPI,
    *,
    prefix: str,
    service: EmbeddingSetService,
    require_admin: Callable[..., Any],
) -> APIRouter:
    """Register ``{prefix}/kb/embedding-sets*`` on ``app``."""
    router = APIRouter(prefix=f"{prefix}/kb/embedding-sets", tags=["admin-kb"])

    @router.get(
        "",
        response_model=EmbeddingSetListResponse,
        responses={**ADMIN_COMMON_RESPONSES},
        summary="List embedding sets with their status and build progress",
    )
    async def list_embedding_sets(identity=Depends(require_admin)) -> EmbeddingSetListResponse:
        reports = await asyncio.to_thread(service.reports)
        return EmbeddingSetListResponse(
            running=service.running, sets=[EmbeddingSetResponse.from_report(report) for report in reports]
        )

    @router.delete(
        "/{provider_id}/{model_id:path}",
        status_code=204,
        responses={
            **ADMIN_COMMON_RESPONSES,
            409: {"model": ErrorResponse, "description": "The set is in use, or a build is running"},
        },
        summary="Delete an embedding set and its vectors",
    )
    async def delete_embedding_set(
        provider_id: str,
        model_id: str,
        force: bool = Query(False, description="Also delete a ready, degraded or building set"),
        identity=Depends(require_admin),
    ) -> None:
        ref = ModelRef(provider_id, model_id)
        try:
            dropped = await asyncio.to_thread(service.drop, ref, force=force)
        except EmbeddingSetNotFoundError:
            raise AdminAPIError(status_code=404, code="not_found", detail=f"No embedding set for '{ref}'") from None
        except EmbeddingSetBusyError as exc:
            raise AdminAPIError(status_code=409, code="build_running", detail=str(exc)) from None
        except EmbeddingSetInUseError as exc:
            raise AdminAPIError(status_code=409, code="embedding_set_in_use", detail=str(exc)) from None
        audit_logger.info(
            "kb.embedding_set.delete",
            extra={
                "action": "kb.embedding_set.delete",
                "actor_user_id": identity.user_id,
                "target_id": str(ref),
                "before": {"status": dropped.status.value, "dimensions": dropped.dimensions, "forced": force},
                "ts": datetime.now(timezone.utc).isoformat(),
            },
        )

    app.include_router(router)
    return router
