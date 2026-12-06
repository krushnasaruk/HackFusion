"""Factory creating configured AIModelProvider adapters with fail-closed safety."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, TypeVar

from pydantic import BaseModel

from app.ai.providers.base import (
    AIModelProvider,
    AIProviderUnavailableError,
    ProviderStructuredResult,
)
from app.ai.providers.mock import MockAIModelProvider
from app.ai.providers.openai_compatible import OpenAICompatibleAIProvider
from app.core.config import Settings

TModel = TypeVar("TModel", bound=BaseModel)


class UnavailableAIProvider:
    """Fail-closed adapter for disabled or unconfigured remote AI providers."""

    def __init__(self, *, provider_name: str, model_name: str, reason: str, code: str) -> None:
        self._provider_name = provider_name
        self._model_name = model_name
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

    async def generate_structured(
        self,
        *,
        task: Literal["extract", "classify"],
        prompt_version: str,
        system_prompt: str,
        input_payload: Mapping[str, Any],
        output_schema: type[TModel],
    ) -> ProviderStructuredResult[TModel]:
        """Always fail safely without performing unauthorized network calls."""
        _ = (task, prompt_version, system_prompt, input_payload, output_schema)
        raise AIProviderUnavailableError(self._reason, code=self._code)


def build_ai_provider(settings: Settings) -> AIModelProvider:
    """Construct the AI provider configured in Settings without external calls on startup."""
    if not settings.ai_triage_enabled or settings.ai_provider == "disabled":
        return UnavailableAIProvider(
            provider_name="disabled",
            model_name=settings.ai_model,
            reason="AI triage is disabled by configuration.",
            code="ai_triage_disabled",
        )

    if settings.ai_provider == "mock":
        return MockAIModelProvider(model_name=settings.ai_model)

    if settings.ai_api_key is None or not settings.ai_base_url:
        return UnavailableAIProvider(
            provider_name=settings.ai_provider,
            model_name=settings.ai_model,
            reason="Remote AI provider credentials or base URL are not configured.",
            code="ai_provider_not_configured",
        )

    return OpenAICompatibleAIProvider(
        base_url=settings.ai_base_url,
        api_key=settings.ai_api_key.get_secret_value(),
        model_name=settings.ai_model,
        timeout_seconds=settings.ai_request_timeout_seconds,
        max_retries=settings.ai_max_retries,
        provider_name=settings.ai_provider,
    )
