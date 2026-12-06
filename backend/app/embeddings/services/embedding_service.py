"""Bounded, dimension-checked embedding service with timeout, validation, and audit."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Sequence
from uuid import uuid4

from app.core.config import Settings
from app.core.errors import ValidationAppError
from app.core.logging import APP_LOGGER_NAME
from app.embeddings.models import (
    BatchEmbeddingResult,
    EmbeddingGenerationResult,
    compute_content_hash,
)
from app.embeddings.providers.base import (
    EmbeddingDimensionMismatchError,
    EmbeddingInvalidOutputError,
    EmbeddingProvider,
    EmbeddingProviderError,
    EmbeddingProviderTimeoutError,
)
from app.interfaces.audit import AuditSink
from app.interfaces.clock import Clock
from app.interfaces.observability import ObservabilityTracer
from app.models.audit import AuditEntry
from app.models.enums import ActorType

_emb_logger = logging.getLogger(f"{APP_LOGGER_NAME}.embeddings")

EMBEDDING_COMPONENT_ID = "embedding_service"


class EmbeddingService:
    """Generates, validates, and audits dense vector embeddings safely."""

    def __init__(
        self,
        *,
        provider: EmbeddingProvider,
        audit_sink: AuditSink,
        clock: Clock,
        settings: Settings,
        tracer: ObservabilityTracer | None = None,
        schema_dimensions: int | None = None,
    ) -> None:
        self._provider = provider
        self._audit_sink = audit_sink
        self._clock = clock
        self._settings = settings
        self._tracer = tracer
        self._schema_dimensions = schema_dimensions or settings.embedding_dimensions

    @property
    def model_name(self) -> str:
        """Configured embedding model identifier."""
        return self._provider.model_name

    @property
    def provider_name(self) -> str:
        """Configured embedding provider identifier."""
        return self._provider.provider_name

    @property
    def dimensions(self) -> int:
        """Validated expected vector dimension count."""
        return self._settings.embedding_dimensions

    def validate_compatible_dimensions(self) -> None:
        """Ensure provider, settings, and pgvector schema dimensions align exactly."""
        expected = self._settings.embedding_dimensions
        if self._provider.dimensions != expected:
            raise EmbeddingDimensionMismatchError(
                f"Embedding provider produces {self._provider.dimensions} dimensions, "
                f"expected {expected}."
            )
        if expected != self._schema_dimensions:
            raise EmbeddingDimensionMismatchError(
                f"Configured embedding_dimensions={expected} does not match "
                f"database vector schema dimension {self._schema_dimensions}."
            )

    def _validate_vector(self, vec: tuple[float, ...]) -> tuple[float, ...]:
        expected = self._settings.embedding_dimensions
        if len(vec) != expected:
            raise EmbeddingDimensionMismatchError(
                f"Provider returned {len(vec)} dimensions, expected {expected}."
            )
        for item in vec:
            if not math.isfinite(item):
                raise EmbeddingInvalidOutputError("Embedding vector contains non-finite value.")
        return vec

    async def generate_single(
        self,
        text: str,
        *,
        actor_id: str = "system:embedding_service",
        request_id: str | None = None,
        record_audit: bool = True,
    ) -> EmbeddingGenerationResult:
        """Generate and validate a single embedding vector without logging raw text."""
        cleaned = text.strip()
        if not cleaned:
            raise ValidationAppError(
                "Input text cannot be empty for embedding generation.",
                code="empty_embedding_input",
            )
        batch = await self.generate_batch(
            (cleaned,),
            actor_id=actor_id,
            request_id=request_id,
            record_audit=record_audit,
        )
        return EmbeddingGenerationResult(
            execution_id=batch.execution_id,
            provider=batch.provider,
            model=batch.model,
            dimensions=batch.dimensions,
            content_hash=batch.content_hashes[0],
            vector=batch.vectors[0],
            reused=False,
            created_at=batch.created_at,
        )

    async def generate_batch(
        self,
        texts: Sequence[str],
        *,
        actor_id: str = "system:embedding_service",
        request_id: str | None = None,
        record_audit: bool = True,
    ) -> BatchEmbeddingResult:
        """Chunk inputs, enforce timeouts and dimensions, and audit execution metadata."""
        self.validate_compatible_dimensions()
        cleaned_texts: list[str] = []
        hashes: list[str] = []
        for raw in texts:
            stripped = raw.strip()
            if not stripped:
                raise ValidationAppError(
                    "All embedding inputs must be non-empty.",
                    code="empty_embedding_input",
                )
            cleaned_texts.append(stripped)
            hashes.append(compute_content_hash(stripped))

        if not cleaned_texts:
            raise ValidationAppError(
                "At least one input text is required for batch embedding.",
                code="empty_embedding_batch",
            )

        now = self._clock.now_utc()
        execution_id = uuid4()
        all_vectors: list[tuple[float, ...]] = []
        batch_size = self._settings.embedding_batch_size

        try:
            for idx in range(0, len(cleaned_texts), batch_size):
                chunk = cleaned_texts[idx : idx + batch_size]
                vectors = await asyncio.wait_for(
                    self._provider.generate_embeddings(chunk),
                    timeout=self._settings.embedding_request_timeout_seconds,
                )
                if len(vectors) != len(chunk):
                    raise EmbeddingInvalidOutputError(
                        "Embedding provider returned mismatched batch count."
                    )
                for vec in vectors:
                    all_vectors.append(self._validate_vector(tuple(float(v) for v in vec)))
        except TimeoutError as exc:
            err = EmbeddingProviderTimeoutError(
                "Embedding generation exceeded configured timeout budget."
            )
            if record_audit:
                await self._audit_execution(
                    execution_id=execution_id,
                    actor_id=actor_id,
                    count=len(cleaned_texts),
                    success=False,
                    reason=err.message,
                    error_code=err.code,
                    request_id=request_id,
                    timestamp=now,
                )
            raise err from exc
        except EmbeddingProviderError as exc:
            if record_audit:
                await self._audit_execution(
                    execution_id=execution_id,
                    actor_id=actor_id,
                    count=len(cleaned_texts),
                    success=False,
                    reason=exc.message,
                    error_code=exc.code,
                    request_id=request_id,
                    timestamp=now,
                )
            raise

        if record_audit:
            await self._audit_execution(
                execution_id=execution_id,
                actor_id=actor_id,
                count=len(all_vectors),
                success=True,
                reason="Generated validated dense embeddings for retrieval/indexing.",
                error_code=None,
                request_id=request_id,
                timestamp=now,
            )

        return BatchEmbeddingResult(
            execution_id=execution_id,
            provider=self._provider.provider_name,
            model=self._provider.model_name,
            dimensions=self._settings.embedding_dimensions,
            vectors=tuple(all_vectors),
            content_hashes=tuple(hashes),
            created_at=now,
        )

    async def _audit_execution(
        self,
        *,
        execution_id: object,
        actor_id: str,
        count: int,
        success: bool,
        reason: str,
        error_code: str | None,
        request_id: str | None,
        timestamp: object,
    ) -> None:
        _ = actor_id  # Preserve sanitized component attribution without raw user strings
        from datetime import datetime as dt

        ts = timestamp if isinstance(timestamp, dt) else self._clock.now_utc()
        await self._audit_sink.record(
            AuditEntry(
                actor_type=ActorType.AI_SYSTEM,
                actor_id=f"ai_system:{EMBEDDING_COMPONENT_ID}",
                action="embedding_batch_generated",
                timestamp=ts,
                component_id=EMBEDDING_COMPONENT_ID,
                reason=reason,
                request_id=request_id,
                metadata={
                    "execution_id": str(execution_id),
                    "provider": self._provider.provider_name,
                    "model": self._provider.model_name,
                    "dimensions": self._settings.embedding_dimensions,
                    "item_count": count,
                    "success": success,
                    "error_code": error_code,
                },
            )
        )
        if self._tracer is not None:
            self._tracer.trace_event(
                "ai.embeddings.batch",
                attributes={
                    "execution_id": str(execution_id),
                    "provider": self._provider.provider_name,
                    "model": self._provider.model_name,
                    "dimensions": self._settings.embedding_dimensions,
                    "item_count": count,
                    "success": success,
                    "error_code": error_code,
                },
            )
        _emb_logger.info(
            "Embedding execution completed",
            extra={
                "context": {
                    "execution_id": str(execution_id),
                    "provider": self._provider.provider_name,
                    "dimensions": self._settings.embedding_dimensions,
                    "item_count": count,
                    "success": success,
                }
            },
        )
