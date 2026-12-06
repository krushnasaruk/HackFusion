"""OpenAI-compatible HTTP EmbeddingProvider adapter with bounded retries and dimension checks."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Sequence
from typing import Any

import httpx

from app.core.logging import APP_LOGGER_NAME
from app.embeddings.providers.base import (
    EmbeddingDimensionMismatchError,
    EmbeddingInvalidOutputError,
    EmbeddingProviderTimeoutError,
    EmbeddingProviderUnavailableError,
)

_logger = logging.getLogger(f"{APP_LOGGER_NAME}.embeddings.openai_compatible")
_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})


def _normalize_vector(raw: Sequence[Any], expected_dim: int) -> tuple[float, ...]:
    if len(raw) != expected_dim:
        raise EmbeddingDimensionMismatchError(
            f"Expected {expected_dim} embedding dimensions, received {len(raw)}."
        )
    vals: list[float] = []
    sq_sum = 0.0
    for item in raw:
        try:
            fval = float(item)
        except (TypeError, ValueError) as exc:
            raise EmbeddingInvalidOutputError("Non-numeric embedding component returned.") from exc
        if not math.isfinite(fval):
            raise EmbeddingInvalidOutputError("Non-finite (NaN/Inf) embedding component returned.")
        vals.append(fval)
        sq_sum += fval * fval
    norm = math.sqrt(sq_sum)
    if norm <= 0.0:
        raise EmbeddingInvalidOutputError("Zero-norm embedding vector returned.")
    return tuple(v / norm for v in vals)


class OpenAICompatibleEmbeddingProvider:
    """Async batch embedding adapter for OpenAI-compatible /embeddings endpoints."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model_name: str,
        dimensions: int,
        batch_size: int = 32,
        timeout_seconds: float = 30.0,
        max_retries: int = 2,
        provider_name: str = "openai_compatible",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model_name = model_name
        self._dimensions = dimensions
        self._batch_size = max(1, batch_size)
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._provider_name = provider_name
        self._transport = transport

    @property
    def provider_name(self) -> str:
        """Identifier of the configured embedding provider."""
        return self._provider_name

    @property
    def model_name(self) -> str:
        """Identifier of the configured embedding model."""
        return self._model_name

    @property
    def dimensions(self) -> int:
        """Vector dimensionality produced by this provider."""
        return self._dimensions

    async def generate_embedding(self, text: str) -> tuple[float, ...]:
        """Generate a single dense normalized embedding for non-empty input text."""
        results = await self.generate_embeddings([text])
        return results[0]

    async def generate_embeddings(self, texts: Sequence[str]) -> tuple[tuple[float, ...], ...]:
        """Generate dense normalized embeddings for a sequence of texts in input order."""
        if not texts:
            return ()
        cleaned_texts: list[str] = []
        for text_in in texts:
            cleaned = text_in.strip()
            if not cleaned:
                raise EmbeddingInvalidOutputError("Cannot generate embedding for empty text.")
            cleaned_texts.append(cleaned)

        all_vectors: list[tuple[float, ...]] = []
        async with httpx.AsyncClient(
            timeout=self._timeout_seconds,
            transport=self._transport,
        ) as client:
            for start in range(0, len(cleaned_texts), self._batch_size):
                chunk = cleaned_texts[start : start + self._batch_size]
                vectors = await self._request_chunk(client, chunk)
                all_vectors.extend(vectors)
        return tuple(all_vectors)

    async def _request_chunk(
        self,
        client: httpx.AsyncClient,
        chunk: list[str],
    ) -> list[tuple[float, ...]]:
        endpoint = f"{self._base_url}/embeddings"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        body: dict[str, Any] = {
            "model": self._model_name,
            "input": chunk,
            "dimensions": self._dimensions,
        }

        response: httpx.Response | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = await client.post(endpoint, headers=headers, json=body)
                if response.status_code in _RETRYABLE_STATUS_CODES:
                    if attempt < self._max_retries:
                        await asyncio.sleep(0.15 * (attempt + 1))
                        continue
                    raise EmbeddingProviderUnavailableError(
                        f"Remote embedding endpoint returned HTTP {response.status_code}."
                    )
                break
            except httpx.TimeoutException as exc:
                if attempt < self._max_retries:
                    await asyncio.sleep(0.15 * (attempt + 1))
                    continue
                raise EmbeddingProviderTimeoutError("Remote embedding request timed out.") from exc
            except httpx.HTTPError as exc:
                if attempt < self._max_retries:
                    await asyncio.sleep(0.15 * (attempt + 1))
                    continue
                _logger.warning(
                    "Remote embedding transport failed",
                    extra={"context": {"error_type": type(exc).__name__}},
                )
                raise EmbeddingProviderUnavailableError(
                    "Remote embedding provider transport error."
                ) from exc

        if response is None or response.status_code >= 400:
            status_code = response.status_code if response is not None else 0
            raise EmbeddingProviderUnavailableError(
                f"Remote embedding provider returned HTTP {status_code}."
            )

        try:
            payload = response.json()
            data = payload.get("data")
            if not isinstance(data, list) or len(data) != len(chunk):
                raise EmbeddingInvalidOutputError(
                    "Embedding response item count does not match input batch size."
                )
            ordered = sorted(
                data,
                key=lambda item: int(item.get("index", 0)) if isinstance(item, dict) else 0,
            )
            vectors: list[tuple[float, ...]] = []
            for item in ordered:
                if not isinstance(item, dict) or not isinstance(item.get("embedding"), list):
                    raise EmbeddingInvalidOutputError("Malformed embedding entry in response.")
                vectors.append(_normalize_vector(item["embedding"], self._dimensions))
            return vectors
        except (
            EmbeddingDimensionMismatchError,
            EmbeddingInvalidOutputError,
        ):
            raise
        except (ValueError, TypeError, KeyError) as exc:
            raise EmbeddingInvalidOutputError("Malformed JSON from embedding endpoint.") from exc
