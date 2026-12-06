"""Provider-independent asynchronous embedding interface and normalized errors."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from app.core.errors import AppError


class EmbeddingProviderError(AppError):
    """Base error raised for normalized embedding generation failures."""

    def __init__(
        self,
        message: str = "Embedding provider failed to generate vector.",
        *,
        code: str = "embedding_provider_error",
        status_code: int = 503,
    ) -> None:
        super().__init__(message, code=code, status_code=status_code)


class EmbeddingProviderUnavailableError(EmbeddingProviderError):
    """Raised when embedding provider is disabled, unconfigured, or unreachable."""

    def __init__(
        self,
        message: str = "Embedding provider is currently unavailable.",
        *,
        code: str = "embedding_provider_unavailable",
    ) -> None:
        super().__init__(message, code=code, status_code=503)


class EmbeddingProviderTimeoutError(EmbeddingProviderError):
    """Raised when embedding generation exceeds the configured timeout budget."""

    def __init__(
        self,
        message: str = "Embedding generation timed out.",
        *,
        code: str = "embedding_provider_timeout",
    ) -> None:
        super().__init__(message, code=code, status_code=503)


class EmbeddingInvalidOutputError(EmbeddingProviderError):
    """Raised when provider output contains NaN/Inf or malformed vectors."""

    def __init__(
        self,
        message: str = "Embedding provider returned malformed or non-finite output.",
        *,
        code: str = "embedding_invalid_output",
    ) -> None:
        super().__init__(message, code=code, status_code=422)


class EmbeddingDimensionMismatchError(EmbeddingProviderError):
    """Raised when provider dimensions conflict with configured pgvector schema dimensions."""

    def __init__(
        self,
        message: str = "Embedding vector dimensions do not match configured schema.",
        *,
        code: str = "embedding_dimension_mismatch",
    ) -> None:
        super().__init__(message, code=code, status_code=422)


class EmbeddingProvider(Protocol):
    """Vendor-neutral asynchronous interface for dense vector embedding generation."""

    @property
    def provider_name(self) -> str:
        """Identifier of the configured embedding provider."""
        ...

    @property
    def model_name(self) -> str:
        """Identifier of the configured embedding model."""
        ...

    @property
    def dimensions(self) -> int:
        """Vector dimensionality produced by this provider."""
        ...

    async def generate_embedding(self, text: str) -> tuple[float, ...]:
        """Generate a single dense normalized embedding for non-empty input text."""
        ...

    async def generate_embeddings(self, texts: Sequence[str]) -> tuple[tuple[float, ...], ...]:
        """Generate dense embeddings for a sequence of texts in input order."""
        ...
