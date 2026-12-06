"""Request and response schemas for Phase 6 historical intelligence and incidents."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.core.security import mask_identifier
from app.models.complaint import ComplaintRecord
from app.models.enums import Channel, ComplaintStatus, Language, UrgencyLevel
from app.models.historical import (
    DuplicateCandidateRecord,
    DuplicateOutcome,
    DuplicateSignalBreakdown,
    HistoricalCaseRecord,
    HistoricalEvidencePackage,
    HistoricalEvidenceSummary,
    HistoricalImportRecord,
    HistoricalSearchHit,
    IncidentComplaintLink,
    IncidentRecord,
    IncidentRelationshipType,
    IncidentStatus,
    ResolutionStatus,
)
from app.schemas.master_data import CsvValidationErrorItem


class HistoricalImportRequest(BaseModel):
    """Admin request to validate or import a CSV dataset of historical cases."""

    model_config = ConfigDict(extra="forbid")

    csv_content: str = Field(min_length=1)
    source_version: str = Field(min_length=1, max_length=64)
    filename: str | None = Field(default=None, max_length=255)
    update_strategy: Literal["preserve_existing", "overwrite"] = "preserve_existing"
    validate_categories: bool = False
    generate_embeddings: bool = True


class HistoricalImportSummary(BaseModel):
    """Summary returned from historical CSV dry-run validation or transactional import."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dry_run: bool
    valid: bool
    source_version: str
    source_type: str
    checksum_sha256: str
    total_rows: int
    inserted_rows: int
    updated_rows: int
    skipped_rows: int
    embeddings_generated: int
    idempotent_replay: bool = False
    errors: list[CsvValidationErrorItem] = Field(default_factory=list)


class HistoricalImportRecordResponse(BaseModel):
    """Sanitized import batch metadata entry."""

    id: UUID
    source_version: str
    source_type: str
    filename: str | None = None
    checksum_sha256: str
    total_rows: int
    inserted_rows: int
    updated_rows: int
    skipped_rows: int
    update_strategy: str
    imported_by: str
    created_at: datetime

    @classmethod
    def from_record(cls, rec: HistoricalImportRecord) -> HistoricalImportRecordResponse:
        return cls(
            id=rec.id,
            source_version=rec.source_version,
            source_type=rec.source_type,
            filename=rec.filename,
            checksum_sha256=rec.checksum_sha256,
            total_rows=rec.total_rows,
            inserted_rows=rec.inserted_rows,
            updated_rows=rec.updated_rows,
            skipped_rows=rec.skipped_rows,
            update_strategy=rec.update_strategy,
            imported_by=rec.imported_by,
            created_at=rec.created_at,
        )


class HistoricalImportListResponse(BaseModel):
    """Paginated list of historical dataset import runs."""

    items: list[HistoricalImportRecordResponse]
    limit: int
    offset: int
    has_more: bool


class HistoricalCaseResponse(BaseModel):
    """Sanitized historical grievance representation without raw vector arrays."""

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
    is_sensitive: bool
    source_type: str
    is_synthetic: bool
    source_version: str

    @classmethod
    def from_record(cls, rec: HistoricalCaseRecord) -> HistoricalCaseResponse:
        restricted = rec.is_sensitive
        desc = (
            "[Confidential sensitive historical record — full narrative restricted]"
            if restricted
            else rec.description
        )
        summary = "[Confidential sensitive historical record]" if restricted else rec.summary
        res_summary = (
            "[Restricted sensitive resolution summary]"
            if (restricted and rec.resolution_summary)
            else rec.resolution_summary
        )
        return cls(
            historical_case_id=rec.historical_case_id,
            category_code=rec.category_code,
            subcategory_code=rec.subcategory_code,
            description=desc,
            summary=summary,
            locality="[REDACTED]" if restricted else rec.locality,
            landmark=None if restricted else rec.landmark,
            jurisdiction=rec.jurisdiction,
            taluka=rec.taluka,
            reported_at=rec.reported_at,
            resolved_at=rec.resolved_at,
            resolution_status=rec.resolution_status,
            resolution_summary=res_summary,
            department_code=rec.department_code,
            is_sensitive=rec.is_sensitive,
            source_type=rec.source_type,
            is_synthetic=rec.is_synthetic,
            source_version=rec.source_version,
        )


class HistoricalCaseListResponse(BaseModel):
    """Paginated list of historical cases."""

    items: list[HistoricalCaseResponse]
    limit: int
    offset: int
    has_more: bool


class HistoricalSearchRequest(BaseModel):
    """Officer/staff semantic + structured search request over historical grievances."""

    model_config = ConfigDict(extra="forbid")

    query_text: str = Field(min_length=3, max_length=3000)
    category_code: str | None = Field(default=None, max_length=64)
    subcategory_code: str | None = Field(default=None, max_length=64)
    locality: str | None = Field(default=None, max_length=160)
    jurisdiction: str | None = Field(default=None, max_length=128)
    taluka: str | None = Field(default=None, max_length=128)
    resolution_status: ResolutionStatus | None = None
    top_k: int | None = Field(default=None, ge=1, le=50)
    min_similarity: float | None = Field(default=None, ge=0.0, le=1.0)


class HistoricalEvidenceResponse(BaseModel):
    """API response wrapping RAG retrieval hits and cited historical evidence summary."""

    query_id: UUID
    rag_enabled: bool
    embedding_model: str
    embedding_dimensions: int
    results: list[HistoricalSearchHit]
    evidence_summary: HistoricalEvidenceSummary
    result_count: int
    created_at: datetime

    @classmethod
    def from_package(cls, pkg: HistoricalEvidencePackage) -> HistoricalEvidenceResponse:
        return cls(
            query_id=pkg.query_id,
            rag_enabled=pkg.rag_enabled,
            embedding_model=pkg.embedding_model,
            embedding_dimensions=pkg.embedding_dimensions,
            results=list(pkg.results),
            evidence_summary=pkg.evidence_summary,
            result_count=pkg.result_count,
            created_at=pkg.created_at,
        )


class HistoricalCompareRequest(BaseModel):
    """Compare either an active complaint ID or query text against a specific historical case."""

    model_config = ConfigDict(extra="forbid")

    historical_case_id: str = Field(min_length=1, max_length=64)
    complaint_id: str | None = Field(default=None, max_length=16)
    query_text: str | None = Field(default=None, max_length=3000)
    category_code: str | None = Field(default=None, max_length=64)
    locality: str | None = Field(default=None, max_length=160)
    jurisdiction: str | None = Field(default=None, max_length=128)


class HistoricalCompareResponse(BaseModel):
    """Structured comparison between current grievance context and a single historical precedent."""

    historical_case_id: str
    semantic_similarity: float
    geographic_match: bool
    category_match: bool
    resolution_status: ResolutionStatus
    similarities: list[str]
    differences: list[str]
    historical_resolution_summary: str | None
    disclaimer: str


class DuplicateCheckRequest(BaseModel):
    """Parameters guiding staff duplicate and related-incident analysis for a complaint."""

    model_config = ConfigDict(extra="forbid")

    jurisdiction: str | None = Field(default=None, max_length=128)
    taluka: str | None = Field(default=None, max_length=128)
    locality: str | None = Field(default=None, max_length=160)
    top_k: int = Field(default=10, ge=1, le=50)


class DuplicateCandidateResponse(BaseModel):
    """Sanitized duplicate candidate payload without leaking internal PII."""

    id: UUID
    complaint_id: str
    candidate_complaint_id: str
    candidate_incident_id: UUID | None = None
    outcome: DuplicateOutcome
    candidate_score: float
    signals: DuplicateSignalBreakdown
    explanation: str
    requires_officer_review: bool
    detected_by_actor: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_record(cls, rec: DuplicateCandidateRecord) -> DuplicateCandidateResponse:
        return cls(
            id=rec.id,
            complaint_id=rec.complaint_id,
            candidate_complaint_id=rec.candidate_complaint_id,
            candidate_incident_id=rec.candidate_incident_id,
            outcome=rec.outcome,
            candidate_score=rec.candidate_score,
            signals=rec.signals,
            explanation=rec.explanation,
            requires_officer_review=rec.requires_officer_review,
            detected_by_actor=rec.detected_by_actor,
            created_at=rec.created_at,
            updated_at=rec.updated_at,
        )


class DuplicateCheckResponse(BaseModel):
    """Structured output returned by duplicate detection / related-complaint endpoints."""

    execution_id: UUID | None = None
    complaint_id: str
    candidates: list[DuplicateCandidateResponse]
    suggested_incident: IncidentRecord | None = None
    requires_officer_review: bool = True
    auto_merged_or_rejected: bool = False
    checked_at: datetime


class IncidentCreateRequest(BaseModel):
    """Authorized staff request creating an operational incident cluster."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=5, max_length=255)
    category_code: str = Field(min_length=2, max_length=64)
    subcategory_code: str | None = Field(default=None, max_length=64)
    jurisdiction: str = Field(min_length=2, max_length=128)
    taluka: str | None = Field(default=None, max_length=128)
    locality: str | None = Field(default=None, max_length=160)
    initial_complaint_id: str | None = Field(default=None, max_length=16)
    linking_reason: str = Field(
        default="Created incident cluster from verified grievance pattern.",
        min_length=5,
        max_length=500,
    )


class IncidentLinkComplaintRequest(BaseModel):
    """Authorized staff request explicitly linking a complaint to an incident."""

    model_config = ConfigDict(extra="forbid")

    complaint_id: str = Field(min_length=5, max_length=16)
    relationship_type: IncidentRelationshipType = IncidentRelationshipType.RELATED
    similarity_score: float | None = Field(default=None, ge=0.0, le=1.0)
    similarity_signals: dict[str, Any] = Field(default_factory=dict)
    linking_reason: str = Field(min_length=5, max_length=500)


class IncidentResponse(BaseModel):
    """Incident metadata view preserving aggregated metrics without deleting complaints."""

    incident_id: UUID
    incident_reference: str
    title: str
    category_code: str
    subcategory_code: str | None = None
    jurisdiction: str
    taluka: str | None = None
    locality: str | None = None
    status: IncidentStatus
    first_reported_at: datetime
    last_reported_at: datetime
    complaint_count: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_record(cls, rec: IncidentRecord) -> IncidentResponse:
        return cls(**rec.model_dump())


class IncidentListResponse(BaseModel):
    """Paginated collection of incident groups."""

    items: list[IncidentResponse]
    limit: int
    offset: int
    has_more: bool


class IncidentComplaintItem(BaseModel):
    """Masked complaint view inside an incident cluster preserving canonical identity."""

    complaint_id: str
    originating_channel: Channel
    masked_user_ref: str
    language: Language
    category_code: str
    category_label: str
    location: str
    urgency: UrgencyLevel
    status: ComplaintStatus
    relationship_type: IncidentRelationshipType
    similarity_score: float | None = None
    linking_reason: str
    linked_by_actor: str
    linked_at: datetime
    complaint_created_at: datetime

    @classmethod
    def from_pair(
        cls, link: IncidentComplaintLink, complaint: ComplaintRecord
    ) -> IncidentComplaintItem:
        return cls(
            complaint_id=complaint.complaint_id,
            originating_channel=complaint.originating_channel,
            masked_user_ref=mask_identifier(complaint.channel_user_ref),
            language=complaint.language,
            category_code=complaint.category_code,
            category_label=complaint.category_label,
            location=complaint.location,
            urgency=complaint.urgency,
            status=complaint.status,
            relationship_type=link.relationship_type,
            similarity_score=link.similarity_score,
            linking_reason=link.linking_reason,
            linked_by_actor=link.linked_by_actor,
            linked_at=link.linked_at,
            complaint_created_at=complaint.created_at,
        )


class IncidentComplaintListResponse(BaseModel):
    """All individual complaints linked under an incident."""

    incident_id: UUID
    complaint_count: int
    items: list[IncidentComplaintItem]


class EmbeddingRebuildRequest(BaseModel):
    """Admin request rebuilding or incrementally synchronizing vector embeddings."""

    model_config = ConfigDict(extra="forbid")

    target: Literal["all", "historical", "complaints"] = "all"
    force_rebuild: bool = False


class EmbeddingRebuildResponse(BaseModel):
    """Execution summary returned by admin embedding maintenance endpoint."""

    execution_id: UUID
    provider: str
    model: str
    dimensions: int
    historical_processed: int
    complaints_processed: int
    reused_count: int
    rebuilt_count: int
    completed_at: datetime


class EmbeddingStatusResponse(BaseModel):
    """Embedding coverage summary excluding raw embedding arrays."""

    provider: str
    model: str
    configured_dimensions: int
    schema_dimensions: int
    historical_cases_total: int
    historical_cases_embedded: int
    complaints_total: int
    complaints_embedded: int
    model_mismatch_count: int
