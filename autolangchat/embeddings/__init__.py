"""Provider-neutral embeddings: clients bound to one embedding model.

:mod:`.client` is what provider adapters implement.
"""

from .client import EmbeddingClient, EmbeddingPurpose

__all__ = ["EmbeddingClient", "EmbeddingPurpose"]
