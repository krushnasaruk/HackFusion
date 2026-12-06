"""Domain models and safety sanitizers for Phase 6 historical intelligence and incidents."""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_INJECTION_PATTERNS = re.compile(
    r"(?:<\s*script[^>]*>.*?<\s*/\s*script\s*>|javascript:|"
    r"ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions|"
    r"system\s*prompt|<\|im_start\|>|<\|im_end\|>|;\s*(?:drop|delete|alter)\s+table)",
    re.IGNORECASE | re.DOTALL,
)


def sanitize_untrusted_historical_text(value: str, *, max_length: int = 240) -> tuple[str, bool]:
    """Strip unsafe instruction-like or script sequences from retrieved historical text.

    Returns (sanitized_excerpt, injection_detected) so retrieved records stay strictly
    untrusted supporting context rather than executable instructions.
    """
    cleaned = " ".join(value.strip().split())
    had_injection = bool(_INJECTION_PATTERNS.search(cleaned))
    if had_injection:
        cleaned = _INJECTION_PATTERNS.sub("[filtered-untrusted-text]", cleaned)
    cleaned = cleaned.replace("<", "&lt;").replace(">", "&gt;")
    if len(cleaned) > max_length:
        cleaned = f"{cleaned[: max_length - 3].rstrip()}..."
    return cleaned, had_injection


def compute_cosine_similarity(
    vec_a: tuple[float, ...] | list[float], vec_b: tuple[float, ...] | list[float]
) -> float:
    """Compute exact normalized cosine similarity clamped safely to [0.0, 1.0]."""
    if len(vec_a) != len(vec_b) or not vec_a:
        raise ValueError("Vector dimension mismatch during similarity comparison.")
    dot = sum(a * b for a, b in zip(vec_a, vec_b, strict=True))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    sim = dot / (norm_a * norm_b)
    return max(0.0, min(1.0, round(sim, 6)))


class ResolutionStatus(StrEnum):
    """Historical case resolution status."""

    RESOLVED = "resolved"
    PENDING = "pending"
    CLOSED = "closed"


class DuplicateOutcome(StrEnum):
    """Explainable multi-signal duplicate/related classification outcome."""

    LIKELY_DUPLICATE = "likely_duplicate"
    RELATED_INCIDENT = "related_incident"
    SIMILAR_BUT_DISTINCT = "similar_but_distinct"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


class IncidentStatus(StrEnum):
    """Lifecycle status of an operational civic/campus incident group."""

    OPEN = "open"
    MONITORING = "monitoring"
    RESOLVED = "resolved"
    CLOSED = "closed"


class IncidentRelationshipType(StrEnum):
    """Explicit complaint-to-incident membership classification."""

    PRIMARY = "primary"
    DUPLICATE = "duplicate"
    RELATED = "related"


class HistoricalCaseRecord(BaseModel):
    """Normalized historical grievance record strictly distinct from active complaints."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    historical_case_id: str
    category_code: str
    subcategory_code: str | None = None
    description: str
    summary: str
    locality: str | None = None
    landmark: str | None = None
    jurisdiction: str
    taluka: str | None = None
    reported_at: datetime
    resolved_at: datetime | None = None
    resolution_status: ResolutionStatus
    resolution_summary: str | None = None
    department_code: str | None = None
    is_sensitive: bool = False
    source_type: str
    is_synthetic: bool = True
    source_version: str
    raw_record: dict[str, Any] = Field(default_factory=dict)
    content_hash: str
    created_at: datetime
    updated_at: datetime

    @field_validator("reported_at", "created_at", "updated_at")
    @classmethod
    def _ensure_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Timestamp must be timezone-aware.")
        return value.astimezone(UTC)

    @field_validator("resolved_at")
    @classmethod
    def _ensure_optional_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("resolved_at must be timezone-aware.")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def _validate_resolution_order(self) -> HistoricalCaseRecord:
        if self.resolved_at is not None and self.resolved_at < self.reported_at:
            raise ValueError("resolved_at cannot precede reported_at.")
        return self


class HistoricalImportRecord(BaseModel):
    """Immutable metadata record of a validated historical dataset import batch."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    source_version: str
    source_type: str
    filename: str | None = None
    checksum_sha256: str
    total_rows: int = Field(ge=0)
    inserted_rows: int = Field(ge=0)
    updated_rows: int = Field(ge=0)
    skipped_rows: int = Field(ge=0)
    update_strategy: str
    imported_by: str
    created_at: datetime


class HistoricalVectorMatch(BaseModel):
    """Historical case paired with vector cosine similarity from storage search."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    record: HistoricalCaseRecord
    similarity_score: float = Field(ge=0.0, le=1.0)
    distance: float = Field(ge=0.0)


class HistoricalSearchHit(BaseModel):
    """Ranked historical evidence item returned by HistoricalRetrievalService."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    historical_case_id: str
    category_code: str
    subcategory_code: str | None = None
    summary: str
    sanitized_excerpt: str
    locality: str | None = None
    landmark: str | None = None
    jurisdiction: str
    taluka: str | None = None
    reported_at: datetime
    resolved_at: datetime | None = None
    resolution_status: ResolutionStatus
    resolution_summary: str | None = None
    source_type: str
    is_synthetic: bool
    is_sensitive: bool
    similarity_score: float = Field(ge=0.0, le=1.0)
    geographic_match: bool
    category_match: bool
    combined_score: float = Field(ge=0.0, le=1.0)
    score_signals: dict[str, float] = Field(default_factory=dict)
    untrusted_content_sanitized: bool = False


class HistoricalEvidenceSummary(BaseModel):
    """Strictly source-grounded historical evidence briefing for officers and triage."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    narrative_summary: str
    source_case_ids: tuple[str, ...] = ()
    similarities: tuple[str, ...] = ()
    differences: tuple[str, ...] = ()
    precedent_outcomes: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    disclaimer: str = (
        "Historical evidence supports officer understanding only; prior resolution does "
        "not guarantee an identical outcome and never overrides institutional policy."
    )


class HistoricalEvidencePackage(BaseModel):
    """Complete RAG retrieval package preserving citations and execution metadata."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    query_id: UUID
    rag_enabled: bool = True
    embedding_model: str
    embedding_dimensions: int
    results: tuple[HistoricalSearchHit, ...] = ()
    evidence_summary: HistoricalEvidenceSummary
    result_count: int = Field(ge=0)
    created_at: datetime


class DuplicateSignalBreakdown(BaseModel):
    """Transparent per-signal breakdown explaining how a duplicate score was computed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    semantic_similarity: float = Field(ge=0.0, le=1.0)
    geographic_similarity: float = Field(ge=0.0, le=1.0)
    temporal_similarity: float = Field(ge=0.0, le=1.0)
    category_compatibility: float = Field(ge=0.0, le=1.0)
    weighted_score: float = Field(ge=0.0, le=1.0)
    geographic_basis: str
    temporal_hours_delta: float | None = Field(default=None, ge=0.0)
    category_match_detail: str
    insufficient_evidence_reason: str | None = None


class DuplicateCandidateRecord(BaseModel):
    """Explainable duplicate or related-incident candidate without modifying complaints."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    complaint_id: str
    candidate_complaint_id: str
    candidate_incident_id: UUID | None = None
    outcome: DuplicateOutcome
    candidate_score: float = Field(ge=0.0, le=1.0)
    signals: DuplicateSignalBreakdown
    explanation: str
    requires_officer_review: bool = True
    detected_by_actor: str
    created_at: datetime
    updated_at: datetime


class IncidentRecord(BaseModel):
    """Shared underlying civic or campus issue grouping linked complaints."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    incident_id: UUID
    incident_reference: str
    title: str
    category_code: str
    subcategory_code: str | None = None
    jurisdiction: str
    taluka: str | None = None
    locality: str | None = None
    status: IncidentStatus = IncidentStatus.OPEN
    first_reported_at: datetime
    last_reported_at: datetime
    complaint_count: int = Field(ge=0)
    created_at: datetime
    updated_at: datetime


class IncidentComplaintLink(BaseModel):
    """Explicit auditable association between an incident and an intact complaint."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    incident_id: UUID
    complaint_id: str
    relationship_type: IncidentRelationshipType
    similarity_score: float | None = Field(default=None, ge=0.0, le=1.0)
    similarity_signals: dict[str, Any] = Field(default_factory=dict)
    linking_reason: str
    linked_by_actor: str
    linked_at: datetime
