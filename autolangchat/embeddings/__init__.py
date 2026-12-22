"""Provider-neutral embeddings: clients bound to one embedding model, and the knowledge base's embedding sets.

:mod:`.client` is what provider adapters implement; :mod:`.sets` is the lifecycle of the vectors one embedding model
produced for the knowledge base.
"""

from .client import EmbeddingClient, EmbeddingPurpose
from .sets import ChunkEmbeddingStatus, EmbeddingSet, EmbeddingSetProgress, EmbeddingSetStatus

__all__ = [
    "ChunkEmbeddingStatus",
    "EmbeddingClient",
    "EmbeddingPurpose",
    "EmbeddingSet",
    "EmbeddingSetProgress",
    "EmbeddingSetStatus",
]
