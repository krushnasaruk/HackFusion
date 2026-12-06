"""Provider-independent embedding abstraction and deterministic mock providers."""

from app.embeddings.models import (
    BatchEmbeddingResult,
    EmbeddingGenerationResult,
    EmbeddingStatusSnapshot,
    EmbeddingVector,
    compute_content_hash,
)
from app.embeddings.providers.base import (
    EmbeddingDimensionMismatchError,
    EmbeddingInvalidOutputError,
    EmbeddingProvider,
    EmbeddingProviderError,
    EmbeddingProviderTimeoutError,
    EmbeddingProviderUnavailableError,
)
from app.embeddings.providers.factory import UnavailableEmbeddingProvider, build_embedding_provider
from app.embeddings.providers.mock import MockEmbeddingProvider
from app.embeddings.services.embedding_service import EmbeddingService

__all__ = [
    "BatchEmbeddingResult",
    "EmbeddingDimensionMismatchError",
    "EmbeddingGenerationResult",
    "EmbeddingInvalidOutputError",
    "EmbeddingProvider",
    "EmbeddingProviderError",
    "EmbeddingProviderTimeoutError",
    "EmbeddingProviderUnavailableError",
    "EmbeddingService",
    "EmbeddingStatusSnapshot",
    "EmbeddingVector",
    "MockEmbeddingProvider",
    "UnavailableEmbeddingProvider",
    "build_embedding_provider",
    "compute_content_hash",
]
