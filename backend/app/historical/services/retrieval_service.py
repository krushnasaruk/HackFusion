"""Evidence-based Historical RAG retrieval service backed by pgvector similarity."""

from __future__ import annotations

import logging
from uuid import uuid4

from app.core.config import Settings
from app.core.errors import NotFoundError
from app.core.logging import APP_LOGGER_NAME
from app.core.security import mask_identifier
from app.embeddings.services.embedding_service import EmbeddingService
from app.interfaces.audit import AuditSink
from app.interfaces.clock import Clock
from app.interfaces.complaint import ComplaintRepository
from app.interfaces.historical import HistoricalRepository
from app.interfaces.observability import ObservabilityTracer
from app.models.audit import AuditEntry
from app.models.enums import ActorType
from app.models.historical import (
    HistoricalEvidencePackage,
    HistoricalEvidenceSummary,
    HistoricalSearchHit,
    ResolutionStatus,
    compute_cosine_similarity,
    sanitize_untrusted_historical_text,
)
from app.schemas.historical import HistoricalCompareRequest, HistoricalCompareResponse

_rag_logger = logging.getLogger(f"{APP_LOGGER_NAME}.historical.rag")

HISTORICAL_RAG_COMPONENT_ID = "historical_rag_service"


def _location_tokens(raw: str | None) -> set[str]:
    if not raw:
        return set()
    stop = {"near", "in", "at", "the", "of", "and", "synthetic"}
    tokens: set[str] = set()
    for part in raw.lower().replace(",", " ").split():
        cleaned = part.strip(".-()")
        if len(cleaned) >= 1 and cleaned not in stop:
            tokens.add(cleaned)
    return tokens


def _evaluate_geography(
    *,
    query_locality: str | None,
    query_jurisdiction: str | None,
    query_taluka: str | None,
    case_locality: str | None,
    case_landmark: str | None,
    case_jurisdiction: str,
    case_taluka: str | None,
) -> tuple[float, bool]:
    q_loc_tokens = _location_tokens(query_locality)
    c_loc_tokens = _location_tokens(case_locality) | _location_tokens(case_landmark)
    if q_loc_tokens and c_loc_tokens:
        overlap = len(q_loc_tokens & c_loc_tokens)
        union = len(q_loc_tokens | c_loc_tokens)
        if (
            query_locality
            and case_locality
            and query_locality.strip().lower() == case_locality.strip().lower()
        ):
            return 1.0, True
        ratio = overlap / union if union > 0 else 0.0
        if ratio >= 0.5:
            return 0.85, True
    if query_taluka and case_taluka and query_taluka.strip().lower() == case_taluka.strip().lower():
        return 0.6, False
    if (
        query_jurisdiction
        and query_jurisdiction.strip().lower() == case_jurisdiction.strip().lower()
    ):
        return 0.35, False
    return 0.0, False


def _evaluate_category(
    *,
    query_category: str | None,
    query_subcategory: str | None,
    case_category: str,
    case_subcategory: str | None,
) -> tuple[float, bool]:
    if not query_category:
        return 0.5, False
    if query_category.strip().lower() == case_category.strip().lower():
        if (
            query_subcategory
            and case_subcategory
            and query_subcategory.strip().lower() == case_subcategory.strip().lower()
        ):
            return 1.0, True
        return 0.8, True
    return 0.0, False


class HistoricalRetrievalService:
    """Retrieves and synthesizes source-grounded historical evidence without overriding policy."""

    def __init__(
        self,
        *,
        historical_repo: HistoricalRepository,
        embedding_service: EmbeddingService,
        audit_sink: AuditSink,
        clock: Clock,
        settings: Settings,
        complaint_repo: ComplaintRepository | None = None,
        tracer: ObservabilityTracer | None = None,
    ) -> None:
        self._repo = historical_repo
        self._embedding_service = embedding_service
        self._audit_sink = audit_sink
        self._clock = clock
        self._settings = settings
        self._complaint_repo = complaint_repo
        self._tracer = tracer

    async def retrieve_evidence(
        self,
        *,
        query_text: str,
        actor_id: str,
        category_code: str | None = None,
        subcategory_code: str | None = None,
        locality: str | None = None,
        jurisdiction: str | None = None,
        taluka: str | None = None,
        resolution_status: ResolutionStatus | None = None,
        top_k: int | None = None,
        min_similarity: float | None = None,
        strict_category_filter: bool = False,
        strict_jurisdiction_filter: bool = False,
        caller_department_code: str | None = None,
        sensitive_mode: bool = False,
        complaint_id: str | None = None,
        request_id: str | None = None,
    ) -> HistoricalEvidencePackage:
        """Search vector historical store and return cited, sanitized evidence package."""
        now = self._clock.now_utc()
        query_id = uuid4()
        resolved_top_k = top_k or self._settings.historical_rag_top_k
        resolved_min_sim = (
            min_similarity
            if min_similarity is not None
            else self._settings.historical_rag_min_similarity
        )

        if not self._settings.historical_rag_enabled:
            summary = HistoricalEvidenceSummary(
                narrative_summary="Historical RAG retrieval is disabled by runtime configuration.",
                limitations=("Historical evidence retrieval disabled via HISTORICAL_RAG_ENABLED.",),
            )
            pkg = HistoricalEvidencePackage(
                query_id=query_id,
                rag_enabled=False,
                embedding_model=self._embedding_service.model_name,
                embedding_dimensions=self._embedding_service.dimensions,
                results=(),
                evidence_summary=summary,
                result_count=0,
                created_at=now,
            )
            await self._record_audit(
                pkg=pkg,
                actor_id=actor_id,
                complaint_id=complaint_id,
                reason="Historical RAG disabled by configuration; returned empty evidence package.",
                request_id=request_id,
            )
            return pkg

        semantic_parts = [
            part.strip()
            for part in (category_code, subcategory_code, query_text, locality)
            if part and part.strip()
        ]
        gen = await self._embedding_service.generate_single(
            " ".join(semantic_parts),
            actor_id=actor_id,
            request_id=request_id,
            record_audit=False,
        )

        # Fetch broad semantic candidates without excluding cross-locality evidence by default.
        candidate_limit = min(150, max(resolved_top_k * 20, 100))
        matches = await self._repo.search_similar_historical_cases(
            gen.vector,
            category_code=category_code if strict_category_filter else None,
            jurisdiction=jurisdiction if strict_jurisdiction_filter else None,
            resolution_status=resolution_status,
            department_code=caller_department_code,
            limit=candidate_limit,
            min_similarity=resolved_min_sim,
        )

        hits: list[HistoricalSearchHit] = []
        for match in matches:
            rec = match.record
            geo_score, geo_match = _evaluate_geography(
                query_locality=locality,
                query_jurisdiction=jurisdiction,
                query_taluka=taluka,
                case_locality=rec.locality,
                case_landmark=rec.landmark,
                case_jurisdiction=rec.jurisdiction,
                case_taluka=rec.taluka,
            )
            cat_score, cat_match = _evaluate_category(
                query_category=category_code,
                query_subcategory=subcategory_code,
                case_category=rec.category_code,
                case_subcategory=rec.subcategory_code,
            )
            res_bonus = 1.0 if rec.resolution_status == ResolutionStatus.RESOLVED else 0.4
            combined = (
                0.60 * match.similarity_score
                + 0.20 * geo_score
                + 0.15 * cat_score
                + 0.05 * res_bonus
            )
            combined = round(max(0.0, min(1.0, combined)), 6)

            must_redact = rec.is_sensitive or sensitive_mode
            raw_excerpt = (
                "[Confidential historical record — redacted narrative summary]"
                if must_redact
                else rec.description
            )
            sanitized_excerpt, had_inj = sanitize_untrusted_historical_text(raw_excerpt)
            raw_summary = "[Confidential historical record]" if must_redact else rec.summary
            sanitized_res_sum: str | None = None
            if rec.resolution_summary:
                if must_redact:
                    sanitized_res_sum = "[Restricted sensitive resolution summary]"
                else:
                    sanitized_res_sum, res_inj = sanitize_untrusted_historical_text(
                        rec.resolution_summary,
                        max_length=220,
                    )
                    had_inj = had_inj or res_inj

            hits.append(
                HistoricalSearchHit(
                    historical_case_id=rec.historical_case_id,
                    category_code=rec.category_code,
                    subcategory_code=rec.subcategory_code,
                    summary=sanitize_untrusted_historical_text(raw_summary, max_length=180)[0],
                    sanitized_excerpt=sanitized_excerpt,
                    locality="[REDACTED]" if must_redact else rec.locality,
                    landmark=None if must_redact else rec.landmark,
                    jurisdiction=rec.jurisdiction,
                    taluka=rec.taluka,
                    reported_at=rec.reported_at,
                    resolved_at=rec.resolved_at,
                    resolution_status=rec.resolution_status,
                    resolution_summary=sanitized_res_sum,
                    source_type=rec.source_type,
                    is_synthetic=rec.is_synthetic,
                    is_sensitive=rec.is_sensitive,
                    similarity_score=match.similarity_score,
                    geographic_match=geo_match,
                    category_match=cat_match,
                    combined_score=combined,
                    score_signals={
                        "semantic": round(match.similarity_score, 4),
                        "geographic": round(geo_score, 4),
                        "category": round(cat_score, 4),
                    },
                    untrusted_content_sanitized=had_inj,
                )
            )

        hits.sort(key=lambda h: (-h.combined_score, -h.similarity_score, h.historical_case_id))
        selected = tuple(hits[:resolved_top_k])
        evidence_summary = self._build_grounded_summary(
            hits=selected,
            query_category=category_code,
            query_locality=locality,
            query_jurisdiction=jurisdiction,
        )

        pkg = HistoricalEvidencePackage(
            query_id=query_id,
            rag_enabled=True,
            embedding_model=gen.model,
            embedding_dimensions=gen.dimensions,
            results=selected,
            evidence_summary=evidence_summary,
            result_count=len(selected),
            created_at=now,
        )
        await self._record_audit(
            pkg=pkg,
            actor_id=actor_id,
            complaint_id=complaint_id,
            reason=(
                f"Retrieved {len(selected)} grounded historical case(s) with model '{gen.model}'."
            ),
            request_id=request_id,
        )
        return pkg

    def _build_grounded_summary(
        self,
        *,
        hits: tuple[HistoricalSearchHit, ...],
        query_category: str | None,
        query_locality: str | None,
        query_jurisdiction: str | None,
    ) -> HistoricalEvidenceSummary:
        if not hits:
            return HistoricalEvidenceSummary(
                narrative_summary=(
                    "No matching historical records exceeded the configured similarity threshold."
                ),
                limitations=(
                    "Cannot establish historical precedent because no matching historical "
                    "records were retrieved.",
                ),
            )

        source_ids = tuple(hit.historical_case_id for hit in hits)
        similarities: list[str] = []
        differences: list[str] = []
        outcomes: list[str] = []
        limitations: list[str] = []

        for hit in hits[:3]:
            similarities.append(
                f"[{hit.historical_case_id}] Semantic match {hit.similarity_score:.2f} "
                f"({hit.category_code}): {hit.summary}"
            )
            if query_locality and hit.locality and not hit.geographic_match:
                differences.append(
                    f"[{hit.historical_case_id}] Reported in '{hit.locality}' "
                    f"(current context: '{query_locality}')."
                )
            if query_category and not hit.category_match:
                differences.append(
                    f"[{hit.historical_case_id}] Category is '{hit.category_code}' "
                    f"(current context: '{query_category}')."
                )
            res_text = hit.resolution_summary or (
                "awaiting resolution"
                if hit.resolution_status == ResolutionStatus.PENDING
                else "no summary stored"
            )
            status_label = (
                "unresolved/pending"
                if hit.resolution_status == ResolutionStatus.PENDING
                else hit.resolution_status.value
            )
            outcomes.append(f"[{hit.historical_case_id}] Status: {status_label} — {res_text}.")

        if any(h.is_synthetic for h in hits):
            limitations.append(
                "Retrieved records carry is_synthetic=true from synthetic benchmark data, "
                "not real institutional records."
            )
        if not query_locality:
            limitations.append(
                "Query lacked specific locality; geographic match could not be verified."
            )
        elif not any(h.geographic_match for h in hits):
            limitations.append(
                "Matched records occurred in different localities and should not be assumed "
                "to be the same incident."
            )
        if not query_jurisdiction:
            limitations.append("Jurisdiction was unspecified in query.")

        resolved_count = sum(1 for h in hits if h.resolution_status == ResolutionStatus.RESOLVED)
        pending_count = sum(1 for h in hits if h.resolution_status == ResolutionStatus.PENDING)
        narrative = (
            f"Found {len(hits)} historical record(s) ({', '.join(source_ids[:3])}): "
            f"{resolved_count} resolved, {pending_count} unresolved/pending. "
            f"Top evidence [{hits[0].historical_case_id}] ({hits[0].category_code}) "
            f"scored {hits[0].similarity_score:.2f} semantic similarity."
        )
        return HistoricalEvidenceSummary(
            narrative_summary=narrative,
            source_case_ids=source_ids,
            similarities=tuple(similarities),
            differences=tuple(differences),
            precedent_outcomes=tuple(outcomes),
            limitations=tuple(limitations),
        )

    async def compare_with_case(
        self,
        payload: HistoricalCompareRequest,
        *,
        actor_id: str,
        caller_department_code: str | None = None,
        request_id: str | None = None,
    ) -> HistoricalCompareResponse:
        """Compare a complaint or free-text query directly against one historical case."""
        case = await self._repo.get_historical_case(payload.historical_case_id)
        if case is None:
            raise NotFoundError(f"Historical case '{payload.historical_case_id}' was not found.")
        if caller_department_code and (
            not case.department_code
            or case.department_code.strip().lower() != caller_department_code.strip().lower()
        ):
            from app.core.errors import AuthorizationError

            raise AuthorizationError(
                "Historical case belongs to a different department outside your assigned scope."
            )

        query_text = (payload.query_text or "").strip()
        cat_code = payload.category_code
        loc = payload.locality
        juris = payload.jurisdiction
        if payload.complaint_id and self._complaint_repo is not None:
            comp = await self._complaint_repo.get_by_id(payload.complaint_id.strip().upper())
            if comp is None:
                raise NotFoundError(f"Complaint '{payload.complaint_id}' was not found.")
            if caller_department_code and (
                not comp.assigned_department_code
                or comp.assigned_department_code.lower() != caller_department_code.strip().lower()
            ):
                from app.core.errors import AuthorizationError

                raise AuthorizationError(
                    "Complaint belongs to a different department outside your assigned scope."
                )
            if not query_text:
                query_text = f"{comp.category_code} {comp.description} {comp.location}"
            cat_code = cat_code or comp.category_code
            loc = loc or comp.location

        q_emb = await self._embedding_service.generate_single(
            query_text or case.description,
            actor_id=actor_id,
            request_id=request_id,
            record_audit=False,
        )
        sub = case.subcategory_code or ""
        loc_str = case.locality or ""
        c_text = f"{case.category_code} {sub} {case.summary} {case.description} {loc_str}"
        c_emb = await self._embedding_service.generate_single(
            c_text,
            actor_id=actor_id,
            request_id=request_id,
            record_audit=False,
        )
        sim = compute_cosine_similarity(q_emb.vector, c_emb.vector)
        _, geo_match = _evaluate_geography(
            query_locality=loc,
            query_jurisdiction=juris,
            query_taluka=None,
            case_locality=case.locality,
            case_landmark=case.landmark,
            case_jurisdiction=case.jurisdiction,
            case_taluka=case.taluka,
        )
        _, cat_match = _evaluate_category(
            query_category=cat_code,
            query_subcategory=None,
            case_category=case.category_code,
            case_subcategory=case.subcategory_code,
        )

        similarities: list[str] = [
            f"Semantic similarity: {sim:.2f} against [{case.historical_case_id}]"
        ]
        differences: list[str] = []
        safe_loc = "[REDACTED]" if case.is_sensitive else (case.locality or case.jurisdiction)
        if geo_match:
            similarities.append(f"Geographic overlap around '{safe_loc}'.")
        else:
            hist_loc = "[REDACTED]" if case.is_sensitive else (case.locality or "unspecified")
            differences.append(
                "Location differs or could not be matched "
                f"(historical case locality: '{hist_loc}')."
            )
        if cat_match:
            similarities.append(f"Matching category '{case.category_code}'.")
        elif cat_code:
            differences.append(
                f"Different category: current '{cat_code}' vs historical '{case.category_code}'."
            )

        res_sum = None
        if case.resolution_summary:
            if case.is_sensitive:
                res_sum = "[Restricted sensitive resolution summary]"
            else:
                res_sum, _ = sanitize_untrusted_historical_text(
                    case.resolution_summary, max_length=250
                )

        return HistoricalCompareResponse(
            historical_case_id=case.historical_case_id,
            semantic_similarity=sim,
            geographic_match=geo_match,
            category_match=cat_match,
            resolution_status=case.resolution_status,
            similarities=similarities,
            differences=differences,
            historical_resolution_summary=res_sum,
            disclaimer=(
                "Historical comparison provides evidence only and never determines outcomes "
                "or overrides policy."
            ),
        )

    async def _record_audit(
        self,
        *,
        pkg: HistoricalEvidencePackage,
        actor_id: str,
        complaint_id: str | None,
        reason: str,
        request_id: str | None,
    ) -> None:
        scores = {h.historical_case_id: h.similarity_score for h in pkg.results}
        await self._audit_sink.record(
            AuditEntry(
                complaint_id=complaint_id,
                actor_type=ActorType.AI_SYSTEM,
                actor_id=f"ai_system:{HISTORICAL_RAG_COMPONENT_ID}",
                action="historical_rag_searched",
                timestamp=pkg.created_at,
                component_id=HISTORICAL_RAG_COMPONENT_ID,
                reason=reason,
                request_id=request_id,
                metadata={
                    "query_id": str(pkg.query_id),
                    "rag_enabled": pkg.rag_enabled,
                    "embedding_model": pkg.embedding_model,
                    "dimensions": pkg.embedding_dimensions,
                    "result_count": pkg.result_count,
                    "retrieved_case_ids": [h.historical_case_id for h in pkg.results],
                    "similarity_scores": scores,
                    "requesting_actor": mask_identifier(actor_id),
                },
            )
        )
        if self._tracer is not None:
            self._tracer.trace_event(
                "ai.historical.rag_search",
                attributes={
                    "query_id": str(pkg.query_id),
                    "embedding_model": pkg.embedding_model,
                    "result_count": pkg.result_count,
                    "retrieved_case_ids": [h.historical_case_id for h in pkg.results],
                },
            )
        _rag_logger.info(
            "Historical RAG retrieval completed",
            extra={
                "context": {
                    "query_id": str(pkg.query_id),
                    "result_count": pkg.result_count,
                    "model": pkg.embedding_model,
                }
            },
        )
