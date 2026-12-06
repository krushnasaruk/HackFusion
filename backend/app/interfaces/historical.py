"""Persistence protocols for Phase 6 historical records, vectors, duplicates, and incidents."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.interfaces.master_data import UpdateStrategy
from app.models.complaint import ComplaintRecord
from app.models.historical import (
    DuplicateCandidateRecord,
    HistoricalCaseRecord,
    HistoricalImportRecord,
    HistoricalVectorMatch,
    IncidentComplaintLink,
    IncidentRecord,
    IncidentStatus,
    ResolutionStatus,
)


@dataclass(frozen=True, slots=True)
class HistoricalImportApplyResult:
    """Counts and affected case IDs returned by repository apply operation."""

    inserted_rows: int
    updated_rows: int
    skipped_rows: int
    affected_case_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class VectorEmbeddingUpsert:
    """Normalized payload to persist a validated historical or complaint embedding."""

    target_id: str
    vector: tuple[float, ...]
    embedding_model: str
    embedding_dimensions: int
    content_hash: str
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ComplaintVectorSearchHit:
    """Active complaint paired with semantic vector similarity score."""

    complaint: ComplaintRecord
    similarity_score: float
    distance: float


class HistoricalRepository(Protocol):
    """Protocol abstracting durable storage for Phase 6 historical cases, vectors, and incidents."""

    async def get_import_by_source_version(
        self, source_version: str
    ) -> HistoricalImportRecord | None:
        """Fetch an import batch record by unique source_version."""
        ...

    async def record_import_batch(self, record: HistoricalImportRecord) -> HistoricalImportRecord:
        """Persist a new historical import batch metadata record."""
        ...

    async def list_imports(
        self, *, limit: int = 50, offset: int = 0
    ) -> Sequence[HistoricalImportRecord]:
        """List historical dataset import batches newest first."""
        ...

    async def apply_historical_cases(
        self,
        cases: Sequence[HistoricalCaseRecord],
        *,
        strategy: UpdateStrategy,
        now: datetime,
    ) -> HistoricalImportApplyResult:
        """Persist validated historical cases honoring preserve_existing or overwrite."""
        ...

    async def get_historical_case(self, historical_case_id: str) -> HistoricalCaseRecord | None:
        """Retrieve a single normalized historical case record by ID."""
        ...

    async def list_historical_cases(
        self,
        *,
        category_code: str | None = None,
        jurisdiction: str | None = None,
        resolution_status: ResolutionStatus | None = None,
        department_code: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Sequence[HistoricalCaseRecord]:
        """List historical records filtered by category, jurisdiction, department, and status."""
        ...

    async def count_historical_cases(self) -> int:
        """Return total stored historical case records."""
        ...

    async def get_historical_embedding_hashes(self) -> dict[str, tuple[str, str]]:
        """Map historical_case_id -> (content_hash, embedding_model) for incremental indexing."""
        ...

    async def upsert_historical_embeddings(
        self,
        items: Sequence[VectorEmbeddingUpsert],
    ) -> int:
        """Insert or update historical vector embeddings, returning count persisted."""
        ...

    async def search_similar_historical_cases(
        self,
        query_vector: tuple[float, ...],
        *,
        category_code: str | None = None,
        jurisdiction: str | None = None,
        resolution_status: ResolutionStatus | None = None,
        department_code: str | None = None,
        limit: int = 10,
        min_similarity: float = 0.0,
    ) -> Sequence[HistoricalVectorMatch]:
        """Search stored historical embeddings using cosine similarity."""
        ...

    async def get_complaint_embedding(
        self, complaint_id: str
    ) -> tuple[tuple[float, ...], str, str] | None:
        """Fetch (vector, embedding_model, content_hash) for complaint_id if stored."""
        ...

    async def list_complaint_embedding_versions(
        self, complaint_ids: Sequence[str] | None = None
    ) -> dict[str, tuple[str, str]]:
        """Fetch {complaint_id: (embedding_model, content_hash)} in bulk."""
        ...

    async def list_incidents_for_complaint(self, complaint_id: str) -> Sequence[IncidentRecord]:
        """List all incidents linked to complaint_id ordered newest activity first."""
        ...

    async def upsert_complaint_embeddings(
        self,
        items: Sequence[VectorEmbeddingUpsert],
    ) -> int:
        """Insert or update active complaint vector embeddings."""
        ...

    async def search_similar_complaints(
        self,
        query_vector: tuple[float, ...],
        *,
        exclude_complaint_id: str | None = None,
        limit: int = 20,
        min_similarity: float = 0.0,
    ) -> Sequence[ComplaintVectorSearchHit]:
        """Search stored complaint embeddings using cosine similarity."""
        ...

    async def list_complaints_for_indexing(
        self, *, limit: int = 500, offset: int = 0
    ) -> Sequence[ComplaintRecord]:
        """List active complaints available for batch embedding maintenance."""
        ...

    async def get_embedding_coverage(
        self, *, expected_model: str
    ) -> tuple[int, int, int, int, int]:
        """Return (hist_total, hist_embedded, comp_total, comp_embedded, model_mismatch_count)."""
        ...

    async def save_duplicate_candidates(
        self,
        complaint_id: str,
        candidates: Sequence[DuplicateCandidateRecord],
    ) -> None:
        """Persist or refresh candidate detection records for a complaint."""
        ...

    async def list_duplicate_candidates(
        self, complaint_id: str
    ) -> Sequence[DuplicateCandidateRecord]:
        """Retrieve stored duplicate candidates for complaint_id ordered by score descending."""
        ...

    async def create_incident(self, incident: IncidentRecord) -> IncidentRecord:
        """Persist a new incident grouping record."""
        ...

    async def get_incident(self, incident_id: UUID) -> IncidentRecord | None:
        """Fetch an incident record by UUID."""
        ...

    async def list_incidents(
        self,
        *,
        status: IncidentStatus | None = None,
        category_code: str | None = None,
        jurisdiction: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Sequence[IncidentRecord]:
        """List incidents ordered by latest activity."""
        ...

    async def find_matching_open_incident(
        self,
        *,
        category_code: str,
        jurisdiction: str,
        locality: str | None,
    ) -> IncidentRecord | None:
        """Find an existing open/monitoring incident matching category & locality."""
        ...

    async def link_complaint_to_incident(
        self,
        link: IncidentComplaintLink,
        *,
        complaint_reported_at: datetime,
        now: datetime,
    ) -> IncidentComplaintLink:
        """Associate an existing complaint with an incident atomically without mutating it."""
        ...

    async def unlink_complaint_from_incident(
        self,
        *,
        incident_id: UUID,
        complaint_id: str,
        now: datetime,
    ) -> bool:
        """Remove a complaint link from an incident without deleting the complaint itself."""
        ...

    async def list_incident_complaints(
        self, incident_id: UUID
    ) -> Sequence[tuple[IncidentComplaintLink, ComplaintRecord]]:
        """List linked complaint records and relationship metadata for an incident."""
        ...
