"""The embeddings client every provider adapter implements.

An :class:`EmbeddingClient` is bound to one embedding model and configured by its
:class:`~autolangchat.providers.base.EmbeddingModelProfile`: the base class applies the profile (query/document
prefixes, input clipping, request batching) and checks every vector's width, so an adapter only implements one
request (:meth:`EmbeddingClient._embed`).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from enum import Enum

from ..exceptions import ConfigurationError, EmbeddingAuthenticationError, EmbeddingDimensionError, EmbeddingError
from ..providers.base import EmbeddingModelProfile, ModelRef


class EmbeddingPurpose(str, Enum):
    """What a text is embedded for; some models embed queries and documents differently (Cohere's ``input_type``)."""

    QUERY = "query"
    DOCUMENT = "document"


class EmbeddingClient(ABC):
    """Embeddings of one model. Subclasses implement :meth:`_embed`, one request for at most ``batch_size`` texts."""

    def __init__(self, profile: EmbeddingModelProfile):
        self._profile = profile

    def __repr__(self) -> str:
        return f"{type(self).__name__}(ref={str(self.ref)!r}, dimensions={self.dimensions})"

    @property
    def profile(self) -> EmbeddingModelProfile:
        return self._profile

    @property
    def ref(self) -> ModelRef:
        return self._profile.ref

    @property
    def model_id(self) -> str:
        return self._profile.ref.model_id

    @property
    def dimensions(self) -> int:
        return self._profile.dimensions

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """One vector per text, in order; texts are prepared as documents and sent ``batch_size`` at a time."""
        vectors: list[list[float]] = []
        for batch in self._profile.batches([self._profile.prepare_document(text) for text in texts]):
            vectors.extend(await self._request(batch, EmbeddingPurpose.DOCUMENT))
        return vectors

    async def embed_query(self, text: str) -> list[float]:
        """The vector of a search query."""
        (vector,) = await self._request([self._profile.prepare_query(text)], EmbeddingPurpose.QUERY)
        return vector

    @abstractmethod
    async def _embed(self, texts: list[str], purpose: EmbeddingPurpose) -> list[list[float]]:
        """One vector per text, in order, from a single request (or one concurrent round of requests)."""

    def _describe_error(self, exc: BaseException) -> str:
        """``exc`` as text that is safe to log; adapters whose errors may echo secrets override this."""
        return str(exc)

    def _is_retryable(self, exc: BaseException) -> bool:
        """Whether ``exc`` may pass on a retry (throttling, a timeout, a server error); adapters refine this."""
        return True

    def _is_authentication_error(self, exc: BaseException) -> bool:
        """Whether ``exc`` rejects the credentials or model access, so no other text can succeed; adapters refine this."""
        return False

    async def _request(self, texts: list[str], purpose: EmbeddingPurpose) -> list[list[float]]:
        try:
            vectors = await self._embed(texts, purpose)
        except EmbeddingError:
            raise
        except Exception as exc:
            # No chain: the cause may carry credentials that _describe_error removed.
            if self._is_authentication_error(exc):
                raise EmbeddingAuthenticationError(
                    f"Embedding request to '{self.ref}' was not authorized: {self._describe_error(exc)}"
                ) from None
            raise EmbeddingError(
                f"Embedding request to '{self.ref}' failed: {self._describe_error(exc)}",
                retryable=self._is_retryable(exc),
            ) from None
        return self._checked(vectors, len(texts))

    def _checked(self, vectors: list[list[float]], expected: int) -> list[list[float]]:
        if len(vectors) != expected:
            raise EmbeddingError(f"Model '{self.ref}' returned {len(vectors)} vector(s) for {expected} text(s)")
        for vector in vectors:
            if len(vector) != self.dimensions:
                raise EmbeddingDimensionError(
                    f"Model '{self.ref}' returned a {len(vector)}-dimensional vector; its embedding profile says "
                    f"{self.dimensions}. Fix the dimensions of its embedding_models entry."
                )
        return [list(vector) for vector in vectors]

    # -- the call surface of the ingestion, retrieval and admin code that predates embedding sets --------------------

    async def generate_embedding(self, text: str, model_id: str | ModelRef | None = None) -> list[float]:
        """:meth:`embed_query`; ``model_id``, when given, must name this client's model."""
        self._check_model(model_id)
        return await self.embed_query(text)

    async def generate_embeddings_batch(
        self, texts: list[str], model_id: str | ModelRef | None = None, batch_size: int | None = None
    ) -> list[list[float]]:
        """:meth:`embed_documents`; the profile's batch size applies, ``batch_size`` is accepted and ignored."""
        self._check_model(model_id)
        return await self.embed_documents(texts)

    def _check_model(self, model_id: str | ModelRef | None) -> None:
        if model_id is None or (isinstance(model_id, str) and not model_id.strip()):
            return
        requested = ModelRef.parse(
            model_id, default_provider_id=self.ref.provider_id, provider_ids={self.ref.provider_id}
        )
        if requested != self.ref:
            raise ConfigurationError(
                f"The embeddings client of '{self.ref}' cannot embed with '{requested}': vectors of different models "
                "are not comparable. Build a client for that model instead."
            )
