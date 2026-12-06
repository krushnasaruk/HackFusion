"""Fail-closed factory selecting the configured EmbeddingProvider."""

from __future__ import annotations

from collections.abc import Sequence

from app.core.config import Settings
from app.embeddings.providers.base import (
    EmbeddingProvider,
    EmbeddingProviderUnavailableError,
)
from app.embeddings.providers.mock import MockEmbeddingProvider
from app.embeddings.providers.openai_compatible import OpenAICompatibleEmbeddingProvider


class UnavailableEmbeddingProvider:
    """Fail-closed adapter used when embeddings are disabled or remotely unconfigured."""

    def __init__(
        self,
        *,
        provider_name: str,
        model_name: str,
        dimensions: int,
        reason: str,
        code: str = "embedding_provider_unavailable",
    ) -> None:
        self._provider_name = provider_name
        self._model_name = model_name
        self._dimensions = dimensions
        self._reason = reason
        self._code = code

    @property
    def provider_name(self) -> str:
        """Configured provider identifier."""
        return self._provider_name

    @property
    def model_name(self) -> str:
        """Configured model identifier."""
        return self._model_name

    @property
    def dimensions(self) -> int:
        """Configured vector dimensionality."""
        return self._dimensions

    async def generate_embedding(self, text: str) -> tuple[float, ...]:
        """Fail cleanly without making unauthorized external calls."""
        _ = text
        raise EmbeddingProviderUnavailableError(self._reason, code=self._code)

    async def generate_embeddings(self, texts: Sequence[str]) -> tuple[tuple[float, ...], ...]:
        """Fail cleanly without making unauthorized external calls."""
        _ = texts
        raise EmbeddingProviderUnavailableError(self._reason, code=self._code)


def build_embedding_provider(settings: Settings) -> EmbeddingProvider:
    """Build EmbeddingProvider according to validated runtime Settings."""
    if settings.embedding_provider == "disabled":
        return UnavailableEmbeddingProvider(
            provider_name="disabled",
            model_name=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
            reason="Embedding provider is disabled by configuration.",
            code="embedding_provider_disabled",
        )

    if settings.embedding_provider == "mock":
        return MockEmbeddingProvider(
            model_name=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
        )

    resolved_key = settings.embedding_api_key or settings.ai_api_key
    resolved_base_url = settings.embedding_base_url or settings.ai_base_url
    if resolved_key is None or not resolved_base_url:
        return UnavailableEmbeddingProvider(
            provider_name=settings.embedding_provider,
            model_name=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
            reason="Remote embedding credentials or base URL are not configured.",
            code="embedding_provider_not_configured",
        )

    return OpenAICompatibleEmbeddingProvider(
        base_url=resolved_base_url,
        api_key=resolved_key.get_secret_value(),
        model_name=settings.embedding_model,
        dimensions=settings.embedding_dimensions,
        batch_size=settings.embedding_batch_size,
        timeout_seconds=settings.embedding_request_timeout_seconds,
        max_retries=settings.ai_max_retries,
        provider_name=settings.embedding_provider,
    )
