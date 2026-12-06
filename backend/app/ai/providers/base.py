"""Provider-independent structured AI inference contract and normalized errors."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Generic, Literal, Protocol, TypeVar

from pydantic import BaseModel

from app.ai.models import ConfidenceSource, TokenUsage
from app.core.errors import AppError

TModel = TypeVar("TModel", bound=BaseModel)


class AIProviderError(AppError):
    """Base error raised for normalized AI provider failures."""

    def __init__(
        self,
        message: str = "AI provider failed to complete request.",
        *,
        code: str = "ai_provider_error",
        status_code: int = 503,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, status_code=status_code, details=details)


class AIProviderUnavailableError(AIProviderError):
    """Raised when an AI provider is disabled, unconfigured, or unreachable."""

    def __init__(
        self,
        message: str = "AI triage provider is currently unavailable.",
        *,
        code: str = "ai_provider_unavailable",
    ) -> None:
        super().__init__(message, code=code, status_code=503)


class AIProviderTimeoutError(AIProviderError):
    """Raised when AI inference exceeds the configured timeout budget."""

    def __init__(
        self,
        message: str = "AI provider inference timed out.",
        *,
        code: str = "ai_provider_timeout",
    ) -> None:
        super().__init__(message, code=code, status_code=503)


class AIProviderInvalidOutputError(AIProviderError):
    """Raised when model output fails JSON decoding or strict Pydantic validation."""

    def __init__(
        self,
        message: str = "AI provider returned invalid structured output.",
        *,
        code: str = "ai_invalid_output",
    ) -> None:
        super().__init__(message, code=code, status_code=422)


@dataclass(frozen=True, slots=True)
class CategoryCandidateContext:
    """Active category metadata supplied strictly from backend master data."""

    category_code: str
    category_name: str
    subcategory_code: str | None
    subcategory_name: str | None
    description: str
    is_sensitive: bool
    requires_identity_hiding: bool
    is_temporary: bool = False


@dataclass(frozen=True, slots=True)
class ProviderStructuredResult(Generic[TModel]):
    """Typed structured response returned by any AIModelProvider implementation."""

    parsed: TModel
    provider: str
    model: str
    confidence_source: ConfidenceSource
    token_usage: TokenUsage
    prompt_version: str


class AIModelProvider(Protocol):
    """Vendor-neutral asynchronous interface for structured grievance AI inference."""

    @property
    def provider_name(self) -> str:
        """Identifier of the configured provider implementation."""
        ...

    @property
    def model_name(self) -> str:
        """Identifier of the model configured for inference."""
        ...

    async def generate_structured(
        self,
        *,
        task: Literal["extract", "classify"],
        prompt_version: str,
        system_prompt: str,
        input_payload: Mapping[str, Any],
        output_schema: type[TModel],
    ) -> ProviderStructuredResult[TModel]:
        """Execute structured async inference and validate output against output_schema."""
        ...
