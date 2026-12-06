"""Explainable multi-signal duplicate detection service for citizen grievances."""

from __future__ import annotations

import logging
import math
import re
from uuid import uuid4

from app.core.config import Settings
from app.core.errors import NotFoundError
from app.core.logging import APP_LOGGER_NAME
from app.core.security import mask_identifier
from app.embeddings.models import compute_content_hash
from app.embeddings.services.embedding_service import EmbeddingService
from app.interfaces.audit import AuditSink
from app.interfaces.clock import Clock
from app.interfaces.complaint import ComplaintRepository
from app.interfaces.historical import HistoricalRepository, VectorEmbeddingUpsert
from app.interfaces.observability import ObservabilityTracer
from app.models.audit import AuditEntry
from app.models.complaint import ComplaintRecord
from app.models.enums import ActorType
from app.models.historical import (
    DuplicateCandidateRecord,
    DuplicateOutcome,
    DuplicateSignalBreakdown,
    IncidentRecord,
)
from app.models.ids import parse_complaint_id
from app.schemas.historical import DuplicateCandidateResponse, DuplicateCheckResponse

_dup_logger = logging.getLogger(f"{APP_LOGGER_NAME}.historical.duplicate")

DUPLICATE_COMPONENT_ID = "duplicate_detection_service"

_GENERIC_LOCATION_TOKENS = frozenset(
    {
        "unknown",
        "unspecified",
        "na",
        "n/a",
        "none",
        "college",
        "campus",
        "hostel",
        "area",
        "city",
        "town",
        "somewhere",
        "here",
        "there",
    }
)
_UNIT_MARKER_REGEX = re.compile(
    r"\b(?:block|sector|building|wing|room|floor|gate|ward|phase|zone)\s+([a-z0-9-]+)\b",
    re.IGNORECASE,
)
_TOPIC_MARKER_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "electrical",
        ("electrical", "switchboard", "wiring", "spark", "breaker", "circuit", "short circuit"),
    ),
    (
        "potable_water",
        (
            "drinking water",
            "water cooler",
            "cooler",
            "tap",
            "water pipeline",
            "pipeline leak",
            "water leak",
            "leaking",
            "पानी",
            "पाणी",
        ),
    ),
    ("solid_waste", ("garbage", "trash", "waste bin", "refuse", "sweeper", "कचरा", "दुर्गंधी")),
    ("storm_drain", ("drain", "drainage", "gutter", "culvert", "stormwater", "silt", "sewage")),
    ("road_traffic", ("pothole", "barricade", "road obstruction", "streetlight", "asphalt")),
    ("safety", ("harassment", "ragging", "assault", "intimidation", "stalking", "छेडछाड", "उत्पीड़न")),
    ("admin", ("certificate", "bonafide", "scholarship", "fee receipt", "exam", "timetable")),
)


def _clean_location_tokens(location: str | None) -> set[str]:
    if not location:
        return set()
    stop = {"near", "in", "at", "the", "of", "and", "synthetic", "inside", "outside", "beside"}
    tokens: set[str] = set()
    for part in location.lower().replace(",", " ").split():
        cleaned = part.strip(".-()")
        if cleaned and cleaned not in stop:
            tokens.add(cleaned)
    return tokens


def _extract_unit_markers(location: str) -> set[str]:
    return {m.group(0).lower().strip() for m in _UNIT_MARKER_REGEX.finditer(location)}


def _is_insufficient_location(location: str | None) -> bool:
    if not location or len(location.strip()) < 3:
        return True
    tokens = _clean_location_tokens(location)
    if not tokens:
        return True
    return tokens.issubset(_GENERIC_LOCATION_TOKENS)


def _topic_signature(text: str) -> set[str]:
    lower = text.lower()
    topics: set[str] = set()
    for topic_name, kws in _TOPIC_MARKER_GROUPS:
        if any(kw in lower for kw in kws):
            topics.add(topic_name)
    return topics


def _score_geography(
    *,
    loc_a: str | None,
    loc_b: str | None,
    jurisdiction: str | None,
) -> tuple[float, str, bool, bool]:
    """Compute (geo_score, basis, insufficient_flag, explicit_mismatch_flag)."""
    _ = jurisdiction
    if (
        loc_a is None
        or loc_b is None
        or _is_insufficient_location(loc_a)
        or _is_insufficient_location(loc_b)
    ):
        return 0.0, "insufficient_location", True, False

    norm_a = " ".join(loc_a.lower().split())
    norm_b = " ".join(loc_b.lower().split())
    if norm_a == norm_b:
        return 1.0, "exact_location_match", False, False

    units_a = _extract_unit_markers(norm_a)
    units_b = _extract_unit_markers(norm_b)
    if units_a and units_b and not (units_a & units_b):
        return 0.0, "distinct_sub_units", False, True

    tokens_a = _clean_location_tokens(norm_a)
    tokens_b = _clean_location_tokens(norm_b)
    specific_a = tokens_a - _GENERIC_LOCATION_TOKENS
    specific_b = tokens_b - _GENERIC_LOCATION_TOKENS

    if specific_a and specific_b:
        specific_overlap = specific_a & specific_b
        if not specific_overlap:
            return 0.0, "distinct_localities", False, True

    overlap = len(tokens_a & tokens_b)
    union = len(tokens_a | tokens_b)
    jaccard = overlap / union if union > 0 else 0.0
    if jaccard >= 0.55 or (units_a and units_b and (units_a & units_b)):
        return round(min(1.0, max(0.85, jaccard)), 4), "matching_locality_tokens", False, False
    if jaccard >= 0.30:
        return round(jaccard, 4), "partial_location_overlap", False, False
    return 0.0, "distinct_localities", False, True


def _score_temporal(ts_a: object, ts_b: object, *, window_hours: int) -> tuple[float, float]:
    from datetime import datetime

    if not isinstance(ts_a, datetime) or not isinstance(ts_b, datetime):
        return 0.0, float(window_hours)
    hours = abs((ts_a - ts_b).total_seconds()) / 3600.0
    if hours <= 24.0:
        return 1.0, round(hours, 2)
    if hours <= 72.0:
        return 0.85, round(hours, 2)
    if hours <= float(window_hours):
        decay = 1.0 - (hours / float(window_hours)) * 0.70
        return round(max(0.25, decay), 4), round(hours, 2)
    beyond = (hours - float(window_hours)) / max(24.0, float(window_hours))
    return round(max(0.0, 0.20 * math.exp(-beyond)), 4), round(hours, 2)


def _score_category_and_context(
    comp_a: ComplaintRecord,
    comp_b: ComplaintRecord,
) -> tuple[float, str, bool]:
    cat_same = comp_a.category_code.strip().lower() == comp_b.category_code.strip().lower()
    topics_a = _topic_signature(comp_a.description)
    topics_b = _topic_signature(comp_b.description)

    contextual_conflict = (bool(topics_a) and bool(topics_b) and not (topics_a & topics_b)) or (
        ("electrical" in topics_a) != ("electrical" in topics_b)
    )

    if not cat_same:
        return 0.0, f"distinct_categories({comp_a.category_code}!={comp_b.category_code})", True
    if contextual_conflict:
        return 0.25, f"same_category_distinct_issue_context({comp_a.category_code})", True
    return 1.0, f"compatible_category({comp_a.category_code})", False


class DuplicateDetectionService:
    """Identifies duplicate and related complaint candidates using multi-signal scoring."""

    def __init__(
        self,
        *,
        complaint_repo: ComplaintRepository,
        historical_repo: HistoricalRepository,
        embedding_service: EmbeddingService,
        audit_sink: AuditSink,
        clock: Clock,
        settings: Settings,
        tracer: ObservabilityTracer | None = None,
    ) -> None:
        self._complaint_repo = complaint_repo
        self._hist_repo = historical_repo
        self._embedding_service = embedding_service
        self._audit_sink = audit_sink
        self._clock = clock
        self._settings = settings
        self._tracer = tracer

    @staticmethod
    def _complaint_embedding_input(rec: ComplaintRecord) -> str:
        return f"{rec.category_code} {rec.description} {rec.location}"

    async def _ensure_complaint_embedding(
        self,
        comp: ComplaintRecord,
        *,
        actor_id: str,
        request_id: str | None,
    ) -> tuple[float, ...]:
        text_in = self._complaint_embedding_input(comp)
        c_hash = compute_content_hash(text_in)
        expected_model = self._embedding_service.model_name
        existing = await self._hist_repo.get_complaint_embedding(comp.complaint_id)
        if existing is not None and existing[1] == expected_model and existing[2] == c_hash:
            return existing[0]

        gen = await self._embedding_service.generate_single(
            text_in,
            actor_id=actor_id,
            request_id=request_id,
            record_audit=False,
        )
        await self._hist_repo.upsert_complaint_embeddings(
            [
                VectorEmbeddingUpsert(
                    target_id=comp.complaint_id,
                    vector=gen.vector,
                    embedding_model=gen.model,
                    embedding_dimensions=gen.dimensions,
                    content_hash=c_hash,
                    updated_at=self._clock.now_utc(),
                )
            ]
        )
        return gen.vector

    async def _sync_unindexed_complaints(self, *, actor_id: str, request_id: str | None) -> None:
        batch: list[ComplaintRecord] = []
        offset = 0
        page_size = 200
        while True:
            page = await self._hist_repo.list_complaints_for_indexing(
                limit=page_size,
                offset=offset,
            )
            if not page:
                break
            batch.extend(page)
            if len(page) < page_size:
                break
            offset += page_size
        if not batch:
            return
        expected_model = self._embedding_service.model_name
        existing_versions = await self._hist_repo.list_complaint_embedding_versions(
            [rec.complaint_id for rec in batch]
        )
        to_upsert: list[tuple[ComplaintRecord, str, str]] = []
        for rec in batch:
            text_in = self._complaint_embedding_input(rec)
            c_hash = compute_content_hash(text_in)
            existing_ver = existing_versions.get(rec.complaint_id)
            if (
                existing_ver is None
                or existing_ver[0] != expected_model
                or existing_ver[1] != c_hash
            ):
                to_upsert.append((rec, text_in, c_hash))
        if not to_upsert:
            return
        gen = await self._embedding_service.generate_batch(
            [item[1] for item in to_upsert],
            actor_id=actor_id,
            request_id=request_id,
            record_audit=False,
        )
        now = self._clock.now_utc()
        upserts = [
            VectorEmbeddingUpsert(
                target_id=to_upsert[idx][0].complaint_id,
                vector=gen.vectors[idx],
                embedding_model=gen.model,
                embedding_dimensions=gen.dimensions,
                content_hash=to_upsert[idx][2],
                updated_at=now,
            )
            for idx in range(len(to_upsert))
        ]
        await self._hist_repo.upsert_complaint_embeddings(upserts)

    async def evaluate_complaint_duplicates(
        self,
        complaint_id: str,
        *,
        actor_id: str,
        jurisdiction: str | None = None,
        locality: str | None = None,
        top_k: int = 10,
        request_id: str | None = None,
    ) -> DuplicateCheckResponse:
        """Analyze candidate duplicate/related complaints without modifying complaint records."""
        cleaned_id = complaint_id.strip().upper()
        parse_complaint_id(cleaned_id)
        target = await self._complaint_repo.get_by_id(cleaned_id)
        if target is None:
            raise NotFoundError(f"Complaint '{cleaned_id}' was not found.")

        now = self._clock.now_utc()
        execution_id = uuid4()
        if not self._settings.duplicate_detection_enabled:
            return DuplicateCheckResponse(
                execution_id=execution_id,
                complaint_id=cleaned_id,
                candidates=[],
                suggested_incident=None,
                requires_officer_review=True,
                auto_merged_or_rejected=False,
                checked_at=now,
            )

        await self._sync_unindexed_complaints(actor_id=actor_id, request_id=request_id)
        target_vec = await self._ensure_complaint_embedding(
            target,
            actor_id=actor_id,
            request_id=request_id,
        )

        vector_hits = await self._hist_repo.search_similar_complaints(
            target_vec,
            exclude_complaint_id=cleaned_id,
            limit=max(top_k * 2, 20),
            min_similarity=0.0,
        )

        w_sem = self._settings.duplicate_weight_semantic
        w_geo = self._settings.duplicate_weight_geographic
        w_temp = self._settings.duplicate_weight_temporal
        w_cat = self._settings.duplicate_weight_category
        total_w = w_sem + w_geo + w_temp + w_cat

        matched_incident: IncidentRecord | None = await self._hist_repo.find_matching_open_incident(
            category_code=target.category_code,
            jurisdiction=jurisdiction or "default",
            locality=locality or target.location,
        )

        candidates: list[DuplicateCandidateRecord] = []
        for hit in vector_hits:
            other = hit.complaint
            sem_score = round(max(0.0, min(1.0, hit.similarity_score)), 4)
            geo_score, geo_basis, missing_geo, geo_mismatch = _score_geography(
                loc_a=locality or target.location,
                loc_b=other.location,
                jurisdiction=jurisdiction,
            )
            temp_score, hours_delta = _score_temporal(
                target.created_at,
                other.created_at,
                window_hours=self._settings.duplicate_temporal_window_hours,
            )
            cat_score, cat_detail, context_conflict = _score_category_and_context(target, other)

            raw_weighted = (
                w_sem * sem_score + w_geo * geo_score + w_temp * temp_score + w_cat * cat_score
            ) / total_w
            weighted_score = round(max(0.0, min(1.0, raw_weighted)), 4)

            insufficient_reason: str | None = None
            if missing_geo:
                outcome = DuplicateOutcome.INSUFFICIENT_EVIDENCE
                insufficient_reason = (
                    "Location metadata is too vague to confirm whether issues share a site."
                )
                explanation = (
                    f"Candidate {other.complaint_id} scored {weighted_score:.2f} overall, but "
                    f"location evidence is insufficient ({geo_basis}); officer review required."
                )
            elif geo_mismatch or context_conflict:
                outcome = (
                    DuplicateOutcome.SIMILAR_BUT_DISTINCT
                    if sem_score >= 0.35
                    else DuplicateOutcome.INSUFFICIENT_EVIDENCE
                )
                insufficient_reason = (
                    f"Non-matching {'geography' if geo_mismatch else 'category/issue context'}."
                )
                explanation = (
                    f"Candidate {other.complaint_id} shares terminology (semantic={sem_score:.2f}) "
                    f"but differs in {geo_basis} / {cat_detail}; do not auto-merge."
                )
            elif (
                weighted_score >= self._settings.duplicate_likely_threshold
                and sem_score >= 0.55
                and geo_score >= 0.50
                and cat_score >= 0.70
                and hours_delta <= float(self._settings.duplicate_temporal_window_hours)
            ):
                outcome = DuplicateOutcome.LIKELY_DUPLICATE
                explanation = (
                    f"Candidate {other.complaint_id} is a likely duplicate "
                    f"(score={weighted_score:.2f}, semantic={sem_score:.2f}, "
                    f"geo={geo_basis}, delta={hours_delta:.1f}h); "
                    "recommended for authorized officer linking review."
                )
            elif (
                weighted_score >= self._settings.duplicate_related_threshold
                and geo_score >= 0.45
                and cat_score >= 0.50
            ):
                outcome = DuplicateOutcome.RELATED_INCIDENT
                explanation = (
                    f"Candidate {other.complaint_id} aligns with a related incident "
                    f"(score={weighted_score:.2f}, geo={geo_basis}, delta={hours_delta:.1f}h); "
                    "officer confirmation required."
                )
            elif sem_score >= 0.45:
                outcome = DuplicateOutcome.SIMILAR_BUT_DISTINCT
                explanation = (
                    f"Candidate {other.complaint_id} shows partial semantic similarity "
                    f"({sem_score:.2f}) without strong overlap (score={weighted_score:.2f})."
                )
            else:
                outcome = DuplicateOutcome.INSUFFICIENT_EVIDENCE
                insufficient_reason = "Weak combined semantic, geographic, and temporal signals."
                explanation = (
                    f"Insufficient duplicate evidence against {other.complaint_id} "
                    f"(score={weighted_score:.2f})."
                )

            signals = DuplicateSignalBreakdown(
                semantic_similarity=sem_score,
                geographic_similarity=geo_score,
                temporal_similarity=temp_score,
                category_compatibility=cat_score,
                weighted_score=weighted_score,
                geographic_basis=geo_basis,
                temporal_hours_delta=hours_delta,
                category_match_detail=cat_detail,
                insufficient_evidence_reason=insufficient_reason,
            )
            candidates.append(
                DuplicateCandidateRecord(
                    id=uuid4(),
                    complaint_id=cleaned_id,
                    candidate_complaint_id=other.complaint_id,
                    candidate_incident_id=(
                        matched_incident.incident_id
                        if matched_incident is not None
                        and outcome
                        in {DuplicateOutcome.LIKELY_DUPLICATE, DuplicateOutcome.RELATED_INCIDENT}
                        else None
                    ),
                    outcome=outcome,
                    candidate_score=weighted_score,
                    signals=signals,
                    explanation=explanation,
                    requires_officer_review=True,
                    detected_by_actor=f"ai_system:{DUPLICATE_COMPONENT_ID}",
                    created_at=now,
                    updated_at=now,
                )
            )

        candidates.sort(key=lambda c: (-c.candidate_score, c.candidate_complaint_id))
        trimmed = candidates[:top_k]
        await self._hist_repo.save_duplicate_candidates(cleaned_id, trimmed)

        likely_count = sum(1 for c in trimmed if c.outcome == DuplicateOutcome.LIKELY_DUPLICATE)
        related_count = sum(1 for c in trimmed if c.outcome == DuplicateOutcome.RELATED_INCIDENT)
        await self._audit_sink.record(
            AuditEntry(
                complaint_id=cleaned_id,
                actor_type=ActorType.AI_SYSTEM,
                actor_id=f"ai_system:{DUPLICATE_COMPONENT_ID}",
                action="duplicate_candidates_evaluated",
                timestamp=now,
                component_id=DUPLICATE_COMPONENT_ID,
                reason=(
                    f"Evaluated {len(trimmed)} duplicate candidate(s) for {cleaned_id} "
                    f"({likely_count} likely_duplicate, {related_count} related_incident) "
                    "without auto-merging or altering complaint status."
                ),
                request_id=request_id,
                metadata={
                    "execution_id": str(execution_id),
                    "candidate_count": len(trimmed),
                    "likely_duplicate_count": likely_count,
                    "related_incident_count": related_count,
                    "suggested_incident_id": (
                        str(matched_incident.incident_id) if matched_incident else None
                    ),
                    "requesting_actor": mask_identifier(actor_id),
                },
            )
        )
        if self._tracer is not None:
            self._tracer.trace_event(
                "ai.duplicate_detection.run",
                attributes={
                    "execution_id": str(execution_id),
                    "complaint_id": cleaned_id,
                    "candidate_count": len(trimmed),
                    "likely_duplicate_count": likely_count,
                },
            )
        _dup_logger.info(
            "Duplicate candidate analysis completed",
            extra={
                "context": {
                    "execution_id": str(execution_id),
                    "complaint_id": cleaned_id,
                    "candidate_count": len(trimmed),
                }
            },
        )
        return DuplicateCheckResponse(
            execution_id=execution_id,
            complaint_id=cleaned_id,
            candidates=[DuplicateCandidateResponse.from_record(c) for c in trimmed],
            suggested_incident=matched_incident,
            requires_officer_review=True,
            auto_merged_or_rejected=False,
            checked_at=now,
        )

    async def get_related_candidates(self, complaint_id: str) -> DuplicateCheckResponse:
        """Retrieve stored duplicate candidates for complaint_id without modifying records."""
        cleaned_id = complaint_id.strip().upper()
        parse_complaint_id(cleaned_id)
        target = await self._complaint_repo.get_by_id(cleaned_id)
        if target is None:
            raise NotFoundError(f"Complaint '{cleaned_id}' was not found.")
        stored = await self._hist_repo.list_duplicate_candidates(cleaned_id)
        matched_incident = await self._hist_repo.find_matching_open_incident(
            category_code=target.category_code,
            jurisdiction="default",
            locality=target.location,
        )
        return DuplicateCheckResponse(
            execution_id=None,
            complaint_id=cleaned_id,
            candidates=[DuplicateCandidateResponse.from_record(c) for c in stored],
            suggested_incident=matched_incident,
            requires_officer_review=True,
            auto_merged_or_rejected=False,
            checked_at=stored[0].updated_at if stored else target.updated_at,
        )
