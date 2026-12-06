"""Typed schemas and content-hashing helpers for grievance embeddings."""

from __future__ import annotations

import hashlib
import math
from datetime import UTC, datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


def compute_content_hash(text: str) -> str:
    """Compute canonical SHA-256 content hash used for incremental embedding reuse."""
    normalized = " ".join(text.strip().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


class EmbeddingVector(BaseModel):
    """Validated finite fixed-dimension dense vector."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    values: tuple[float, ...]
    dimensions: int = Field(ge=32, le=2000)

    @field_validator("values")
    @classmethod
    def _validate_finite(cls, vals: tuple[float, ...]) -> tuple[float, ...]:
        if not vals:
            raise ValueError("Embedding vector cannot be empty.")
        for item in vals:
            if not math.isfinite(item):
                raise ValueError("Embedding vector contains non-finite values.")
        return vals


class EmbeddingGenerationResult(BaseModel):
    """Result from generating or reusing a single embedding vector."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    execution_id: UUID
    provider: str
    model: str
    dimensions: int
    content_hash: str
    vector: tuple[float, ...]
    reused: bool = False
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def _ensure_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("created_at must be timezone-aware.")
        return value.astimezone(UTC)


class BatchEmbeddingResult(BaseModel):
    """Batch embedding output preserving positional correspondence with inputs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    execution_id: UUID
    provider: str
    model: str
    dimensions: int
    vectors: tuple[tuple[float, ...], ...]
    content_hashes: tuple[str, ...]
    created_at: datetime


class EmbeddingStatusSnapshot(BaseModel):
    """Operational summary of stored vector coverage without exposing raw embeddings."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str
    model: str
    configured_dimensions: int
    schema_dimensions: int
    historical_cases_total: int
    historical_cases_embedded: int
    complaints_total: int
    complaints_embedded: int
    model_mismatch_count: int
