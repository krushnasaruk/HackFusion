"""In-memory repository adapter for Phase 6 historical intelligence unit tests."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from app.core.errors import ConflictError, NotFoundError
from app.infrastructure.complaint_repository import InMemoryComplaintRepository
from app.interfaces.historical import (
    ComplaintVectorSearchHit,
    HistoricalImportApplyResult,
    VectorEmbeddingUpsert,
)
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
    compute_cosine_similarity,
)


class InMemoryHistoricalRepository:
    """Thread-safe/async-safe in-memory HistoricalRepository test double."""

    def __init__(
        self,
        *,
        complaint_repository: InMemoryComplaintRepository | None = None,
        schema_dimensions: int = 384,
    ) -> None:
        self._complaint_repo = complaint_repository
        self._schema_dimensions = schema_dimensions
        self._lock = asyncio.Lock()
        self._imports: dict[str, HistoricalImportRecord] = {}
        self._cases: dict[str, HistoricalCaseRecord] = {}
        self._case_embeddings: dict[str, tuple[tuple[float, ...], str, int, str]] = {}
        self._complaint_embeddings: dict[str, tuple[tuple[float, ...], str, int, str]] = {}
        self._duplicate_candidates: dict[str, list[DuplicateCandidateRecord]] = {}
        self._incidents: dict[UUID, IncidentRecord] = {}
        self._incident_links: dict[tuple[UUID, str], IncidentComplaintLink] = {}

    async def get_import_by_source_version(
        self, source_version: str
    ) -> HistoricalImportRecord | None:
        async with self._lock:
            return self._imports.get(source_version.strip())

    async def record_import_batch(self, record: HistoricalImportRecord) -> HistoricalImportRecord:
        async with self._lock:
            if record.source_version in self._imports:
                raise ConflictError(
                    f"Historical import version '{record.source_version}' already exists.",
                    code="duplicate_import_version",
                )
            self._imports[record.source_version] = record
            return record

    async def list_imports(
        self, *, limit: int = 50, offset: int = 0
    ) -> Sequence[HistoricalImportRecord]:
        async with self._lock:
            ordered = sorted(
                self._imports.values(),
                key=lambda item: item.created_at,
                reverse=True,
            )
            return tuple(ordered[offset : offset + limit])

    async def apply_historical_cases(
        self,
        cases: Sequence[HistoricalCaseRecord],
        *,
        strategy: UpdateStrategy,
        now: datetime,
    ) -> HistoricalImportApplyResult:
        inserted = 0
        updated = 0
        skipped = 0
        affected: list[str] = []
        async with self._lock:
            for item in cases:
                existing = self._cases.get(item.historical_case_id)
                if existing is None:
                    self._cases[item.historical_case_id] = item
                    inserted += 1
                    affected.append(item.historical_case_id)
                elif strategy == "overwrite":
                    self._cases[item.historical_case_id] = item.model_copy(
                        update={
                            "id": existing.id,
                            "created_at": existing.created_at,
                            "updated_at": now,
                        }
                    )
                    updated += 1
                    affected.append(item.historical_case_id)
                else:
                    skipped += 1
        return HistoricalImportApplyResult(
            inserted_rows=inserted,
            updated_rows=updated,
            skipped_rows=skipped,
            affected_case_ids=tuple(affected),
        )

    async def get_historical_case(self, historical_case_id: str) -> HistoricalCaseRecord | None:
        async with self._lock:
            return self._cases.get(historical_case_id.strip())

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
        async with self._lock:
            rows = list(self._cases.values())
            if category_code is not None:
                rows = [r for r in rows if r.category_code == category_code]
            if jurisdiction is not None:
                rows = [r for r in rows if r.jurisdiction.lower() == jurisdiction.lower()]
            if resolution_status is not None:
                rows = [r for r in rows if r.resolution_status == resolution_status]
            if department_code is not None:
                norm_dept = department_code.strip().lower()
                rows = [
                    r for r in rows if r.department_code and r.department_code.lower() == norm_dept
                ]
            rows.sort(key=lambda r: r.reported_at, reverse=True)
            return tuple(rows[offset : offset + limit])

    async def count_historical_cases(self) -> int:
        async with self._lock:
            return len(self._cases)

    async def get_historical_embedding_hashes(self) -> dict[str, tuple[str, str]]:
        async with self._lock:
            return {cid: (meta[3], meta[1]) for cid, meta in self._case_embeddings.items()}

    async def upsert_historical_embeddings(
        self,
        items: Sequence[VectorEmbeddingUpsert],
    ) -> int:
        count = 0
        async with self._lock:
            for item in items:
                if (
                    item.embedding_dimensions != self._schema_dimensions
                    or len(item.vector) != self._schema_dimensions
                ):
                    raise ValueError("Vector dimensions mismatch in historical embedding upsert.")
                self._case_embeddings[item.target_id] = (
                    item.vector,
                    item.embedding_model,
                    item.embedding_dimensions,
                    item.content_hash,
                )
                count += 1
        return count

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
        norm_dept = department_code.strip().lower() if department_code else None
        async with self._lock:
            scored: list[HistoricalVectorMatch] = []
            for cid, emb_data in self._case_embeddings.items():
                case = self._cases.get(cid)
                if case is None:
                    continue
                if category_code is not None and case.category_code != category_code:
                    continue
                if jurisdiction is not None and case.jurisdiction.lower() != jurisdiction.lower():
                    continue
                if resolution_status is not None and case.resolution_status != resolution_status:
                    continue
                if norm_dept is not None and (
                    not case.department_code or case.department_code.lower() != norm_dept
                ):
                    continue
                sim = compute_cosine_similarity(query_vector, emb_data[0])
                if sim >= min_similarity:
                    scored.append(
                        HistoricalVectorMatch(
                            record=case,
                            similarity_score=sim,
                            distance=max(0.0, 1.0 - sim),
                        )
                    )
            scored.sort(key=lambda m: (-m.similarity_score, m.record.historical_case_id))
            return tuple(scored[:limit])

    async def get_complaint_embedding(
        self, complaint_id: str
    ) -> tuple[tuple[float, ...], str, str] | None:
        async with self._lock:
            found = self._complaint_embeddings.get(complaint_id)
            if found is None:
                return None
            return found[0], found[1], found[3]

    async def list_complaint_embedding_versions(
        self, complaint_ids: Sequence[str] | None = None
    ) -> dict[str, tuple[str, str]]:
        async with self._lock:
            target_set = set(complaint_ids) if complaint_ids is not None else None
            return {
                cid: (meta[1], meta[3])
                for cid, meta in self._complaint_embeddings.items()
                if target_set is None or cid in target_set
            }

    async def upsert_complaint_embeddings(
        self,
        items: Sequence[VectorEmbeddingUpsert],
    ) -> int:
        count = 0
        async with self._lock:
            for item in items:
                if (
                    item.embedding_dimensions != self._schema_dimensions
                    or len(item.vector) != self._schema_dimensions
                ):
                    raise ValueError("Vector dimensions mismatch in complaint embedding upsert.")
                self._complaint_embeddings[item.target_id] = (
                    item.vector,
                    item.embedding_model,
                    item.embedding_dimensions,
                    item.content_hash,
                )
                count += 1
        return count

    async def search_similar_complaints(
        self,
        query_vector: tuple[float, ...],
        *,
        exclude_complaint_id: str | None = None,
        limit: int = 20,
        min_similarity: float = 0.0,
    ) -> Sequence[ComplaintVectorSearchHit]:
        complaints_by_id: dict[str, ComplaintRecord] = {}
        if self._complaint_repo is not None:
            for rec in self._complaint_repo._by_id.values():
                complaints_by_id[rec.complaint_id] = rec

        async with self._lock:
            hits: list[ComplaintVectorSearchHit] = []
            for comp_id, emb_data in self._complaint_embeddings.items():
                if exclude_complaint_id is not None and comp_id == exclude_complaint_id:
                    continue
                found_rec = complaints_by_id.get(comp_id)
                if found_rec is None:
                    continue
                sim = compute_cosine_similarity(query_vector, emb_data[0])
                if sim >= min_similarity:
                    hits.append(
                        ComplaintVectorSearchHit(
                            complaint=found_rec,
                            similarity_score=sim,
                            distance=max(0.0, 1.0 - sim),
                        )
                    )
            hits.sort(key=lambda h: (-h.similarity_score, h.complaint.complaint_id))
            return tuple(hits[:limit])

    async def list_complaints_for_indexing(
        self, *, limit: int = 500, offset: int = 0
    ) -> Sequence[ComplaintRecord]:
        if self._complaint_repo is None:
            return ()
        records = sorted(
            self._complaint_repo._by_id.values(),
            key=lambda r: r.created_at,
        )
        return tuple(records[offset : offset + limit])

    async def get_embedding_coverage(
        self, *, expected_model: str
    ) -> tuple[int, int, int, int, int]:
        comp_total = len(self._complaint_repo._by_id) if self._complaint_repo else 0
        async with self._lock:
            hist_total = len(self._cases)
            hist_emb = len(self._case_embeddings)
            comp_emb = len(self._complaint_embeddings)
            mismatch = sum(
                1 for emb in self._case_embeddings.values() if emb[1] != expected_model
            ) + sum(1 for emb in self._complaint_embeddings.values() if emb[1] != expected_model)
            return hist_total, hist_emb, comp_total, comp_emb, mismatch

    async def save_duplicate_candidates(
        self,
        complaint_id: str,
        candidates: Sequence[DuplicateCandidateRecord],
    ) -> None:
        async with self._lock:
            self._duplicate_candidates[complaint_id] = list(candidates)

    async def list_duplicate_candidates(
        self, complaint_id: str
    ) -> Sequence[DuplicateCandidateRecord]:
        async with self._lock:
            items = list(self._duplicate_candidates.get(complaint_id, ()))
            items.sort(key=lambda c: c.candidate_score, reverse=True)
            return tuple(items)

    async def create_incident(self, incident: IncidentRecord) -> IncidentRecord:
        async with self._lock:
            self._incidents[incident.incident_id] = incident
            return incident

    async def get_incident(self, incident_id: UUID) -> IncidentRecord | None:
        async with self._lock:
            return self._incidents.get(incident_id)

    async def list_incidents(
        self,
        *,
        status: IncidentStatus | None = None,
        category_code: str | None = None,
        jurisdiction: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Sequence[IncidentRecord]:
        async with self._lock:
            rows = list(self._incidents.values())
            if status is not None:
                rows = [r for r in rows if r.status == status]
            if category_code is not None:
                rows = [r for r in rows if r.category_code == category_code]
            if jurisdiction is not None:
                rows = [r for r in rows if r.jurisdiction.lower() == jurisdiction.lower()]
            rows.sort(key=lambda r: r.last_reported_at, reverse=True)
            return tuple(rows[offset : offset + limit])

    async def find_matching_open_incident(
        self,
        *,
        category_code: str,
        jurisdiction: str,
        locality: str | None,
    ) -> IncidentRecord | None:
        async with self._lock:
            for item in self._incidents.values():
                if item.status not in {IncidentStatus.OPEN, IncidentStatus.MONITORING}:
                    continue
                if item.category_code != category_code:
                    continue
                if item.jurisdiction.lower() != jurisdiction.lower():
                    continue
                if locality and item.locality and item.locality.lower() == locality.lower():
                    return item
                if not locality and not item.locality:
                    return item
            return None

    async def link_complaint_to_incident(
        self,
        link: IncidentComplaintLink,
        *,
        complaint_reported_at: datetime,
        now: datetime,
    ) -> IncidentComplaintLink:
        async with self._lock:
            inc = self._incidents.get(link.incident_id)
            if inc is None:
                raise NotFoundError(f"Incident '{link.incident_id}' not found.")
            key = (link.incident_id, link.complaint_id)
            if key in self._incident_links:
                raise ConflictError(
                    f"Complaint '{link.complaint_id}' is already linked to incident "
                    f"'{link.incident_id}'.",
                    code="duplicate_incident_link",
                )
            self._incident_links[key] = link
            new_count = sum(1 for k in self._incident_links if k[0] == link.incident_id)
            first_dt = min(inc.first_reported_at, complaint_reported_at)
            last_dt = max(inc.last_reported_at, complaint_reported_at)
            self._incidents[link.incident_id] = inc.model_copy(
                update={
                    "complaint_count": new_count,
                    "first_reported_at": first_dt,
                    "last_reported_at": last_dt,
                    "updated_at": now,
                }
            )
            return link

    async def unlink_complaint_from_incident(
        self,
        *,
        incident_id: UUID,
        complaint_id: str,
        now: datetime,
    ) -> bool:
        async with self._lock:
            key = (incident_id, complaint_id)
            if key not in self._incident_links:
                return False
            del self._incident_links[key]
            inc = self._incidents.get(incident_id)
            if inc is not None:
                new_count = sum(1 for k in self._incident_links if k[0] == incident_id)
                self._incidents[incident_id] = inc.model_copy(
                    update={"complaint_count": new_count, "updated_at": now}
                )
            return True

    async def list_incident_complaints(
        self, incident_id: UUID
    ) -> Sequence[tuple[IncidentComplaintLink, ComplaintRecord]]:
        async with self._lock:
            links = [lnk for (iid, _), lnk in self._incident_links.items() if iid == incident_id]
            links.sort(key=lambda item: item.linked_at)
            result: list[tuple[IncidentComplaintLink, ComplaintRecord]] = []
            for lnk in links:
                if self._complaint_repo is not None:
                    comp = self._complaint_repo._by_id.get(lnk.complaint_id)
                    if comp is not None:
                        result.append((lnk, comp))
            return tuple(result)

    async def list_incidents_for_complaint(self, complaint_id: str) -> Sequence[IncidentRecord]:
        cleaned = complaint_id.strip().upper()
        async with self._lock:
            inc_ids = {iid for (iid, cid) in self._incident_links if cid == cleaned}
            matched = [self._incidents[iid] for iid in inc_ids if iid in self._incidents]
        matched.sort(key=lambda item: item.last_reported_at, reverse=True)
        return tuple(matched)
