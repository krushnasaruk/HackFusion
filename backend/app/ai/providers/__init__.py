"""Provider-independent AI model abstractions, mock adapter, and factory."""

from app.ai.providers.base import (
    AIModelProvider,
    AIProviderError,
    AIProviderInvalidOutputError,
    AIProviderTimeoutError,
    AIProviderUnavailableError,
    CategoryCandidateContext,
    ProviderStructuredResult,
)
from app.ai.providers.factory import build_ai_provider
from app.ai.providers.mock import MockAIModelProvider

__all__ = [
    "AIModelProvider",
    "AIProviderError",
    "AIProviderInvalidOutputError",
    "AIProviderTimeoutError",
    "AIProviderUnavailableError",
    "CategoryCandidateContext",
    "MockAIModelProvider",
    "ProviderStructuredResult",
    "build_ai_provider",
]
