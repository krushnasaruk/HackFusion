"""In-memory PredictionRepository for isolated Phase 7 unit tests."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from app.core.errors import ConflictError, NotFoundError
from app.infrastructure.complaint_repository import InMemoryComplaintRepository
from app.infrastructure.historical_repository import InMemoryHistoricalRepository
from app.infrastructure.policy_repository import InMemoryPolicyRepository
from app.interfaces.prediction import ComplaintPolicyContext
from app.models.complaint import ComplaintRecord
from app.models.historical import HistoricalCaseRecord, IncidentRecord
from app.models.prediction import (
    PredictiveModelRunRecord,
    ProactiveRecommendationRecord,
    RecommendationStatus,
    RecommendationTargetType,
    RiskLevel,
    SLAPredictionRecord,
)


class InMemoryPredictionRepository:
    """Async-safe in-memory store backing Phase 7 predictions, analytics, and recommendations."""

    def __init__(
        self,
        *,
        complaint_repository: InMemoryComplaintRepository,
        historical_repository: InMemoryHistoricalRepository,
        policy_repository: InMemoryPolicyRepository,
    ) -> None:
        self._complaint_repo = complaint_repository
        self._historical_repo = historical_repository
        self._policy_repo = policy_repository
        self._lock = asyncio.Lock()
        self._model_runs: dict[str, PredictiveModelRunRecord] = {}
        self._predictions: list[SLAPredictionRecord] = []
        self._recommendations: dict[UUID, ProactiveRecommendationRecord] = {}

    async def save_model_run(
        self,
        record: PredictiveModelRunRecord,
        *,
        activate: bool = True,
    ) -> PredictiveModelRunRecord:
        async with self._lock:
            if record.model_version in self._model_runs:
                raise ConflictError(
                    f"Model version '{record.model_version}' already exists.",
                    code="duplicate_model_version",
                )
            if activate:
                for key, existing in list(self._model_runs.items()):
                    if existing.is_active:
                        self._model_runs[key] = existing.model_copy(update={"is_active": False})
            stored = record.model_copy(update={"is_active": activate})
            self._model_runs[stored.model_version] = stored
            return stored

    async def get_active_model_run(self) -> PredictiveModelRunRecord | None:
        async with self._lock:
            for run in self._model_runs.values():
                if run.is_active:
                    return run
            return None

    async def list_model_runs(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> Sequence[PredictiveModelRunRecord]:
        async with self._lock:
            rows = sorted(self._model_runs.values(), key=lambda r: r.created_at, reverse=True)
            return tuple(rows[offset : offset + limit])

    async def save_sla_prediction(
        self,
        prediction: SLAPredictionRecord,
    ) -> SLAPredictionRecord:
        async with self._lock:
            self._predictions.append(prediction)
            return prediction

    async def get_latest_prediction_for_complaint(
        self,
        complaint_id: str,
    ) -> SLAPredictionRecord | None:
        async with self._lock:
            matches = [p for p in self._predictions if p.complaint_id == complaint_id]
            if not matches:
                return None
            matches.sort(key=lambda p: p.prediction_timestamp, reverse=True)
            return matches[0]

    async def list_recent_predictions(
        self,
        *,
        limit: int = 200,
    ) -> Sequence[SLAPredictionRecord]:
        async with self._lock:
            rows = sorted(
                self._predictions,
                key=lambda p: p.prediction_timestamp,
                reverse=True,
            )
            return tuple(rows[:limit])

    async def create_recommendation(
        self,
        recommendation: ProactiveRecommendationRecord,
    ) -> ProactiveRecommendationRecord:
        async with self._lock:
            self._recommendations[recommendation.recommendation_id] = recommendation
            return recommendation

    async def get_recommendation(
        self,
        recommendation_id: UUID,
    ) -> ProactiveRecommendationRecord | None:
        async with self._lock:
            return self._recommendations.get(recommendation_id)

    async def find_pending_recommendation(
        self,
        *,
        recommendation_type: str,
        target_type: RecommendationTargetType,
        target_id: str,
    ) -> ProactiveRecommendationRecord | None:
        async with self._lock:
            for item in self._recommendations.values():
                if (
                    item.status == RecommendationStatus.PENDING_REVIEW
                    and item.recommendation_type.value == recommendation_type
                    and item.target_type == target_type
                    and item.target_id == target_id
                ):
                    return item
            return None

    async def list_recommendations(
        self,
        *,
        status: RecommendationStatus | None = None,
        risk_level: RiskLevel | None = None,
        target_type: RecommendationTargetType | None = None,
        department_code: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Sequence[ProactiveRecommendationRecord]:
        async with self._lock:
            rows = list(self._recommendations.values())
            if status is not None:
                rows = [r for r in rows if r.status == status]
            if risk_level is not None:
                rows = [r for r in rows if r.risk_level == risk_level]
            if target_type is not None:
                rows = [r for r in rows if r.target_type == target_type]
            if department_code is not None:
                dept_norm = department_code.strip().lower()
                rows = [
                    r for r in rows if r.department_code and r.department_code.lower() == dept_norm
                ]
            rows.sort(key=lambda r: r.created_at, reverse=True)
            return tuple(rows[offset : offset + limit])

    async def review_recommendation(
        self,
        recommendation_id: UUID,
        *,
        new_status: RecommendationStatus,
        reviewed_by_actor_id: str,
        review_notes: str | None,
        reviewed_at: datetime,
    ) -> ProactiveRecommendationRecord:
        async with self._lock:
            existing = self._recommendations.get(recommendation_id)
            if existing is None:
                raise NotFoundError(f"Recommendation '{recommendation_id}' was not found.")
            if existing.status != RecommendationStatus.PENDING_REVIEW:
                raise ConflictError(
                    f"Recommendation '{recommendation_id}' has already been reviewed "
                    f"({existing.status.value}).",
                    code="recommendation_already_reviewed",
                )
            updated = existing.model_copy(
                update={
                    "status": new_status,
                    "reviewed_by_actor_id": reviewed_by_actor_id,
                    "review_notes": review_notes,
                    "reviewed_at": reviewed_at,
                    "updated_at": reviewed_at,
                }
            )
            self._recommendations[recommendation_id] = updated
            return updated

    async def list_all_complaints(self, *, limit: int = 2000) -> Sequence[ComplaintRecord]:
        rows = sorted(
            self._complaint_repo._by_id.values(),
            key=lambda c: c.created_at,
            reverse=True,
        )
        return tuple(rows[:limit])

    async def list_all_historical_cases(
        self, *, limit: int = 5000
    ) -> Sequence[HistoricalCaseRecord]:
        return await self._historical_repo.list_historical_cases(limit=limit, offset=0)

    async def list_all_incidents(self, *, limit: int = 1000) -> Sequence[IncidentRecord]:
        return await self._historical_repo.list_incidents(limit=limit, offset=0)

    async def get_complaint_incident_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for iid, cid in self._historical_repo._incident_links:
            inc = self._historical_repo._incidents.get(iid)
            if inc is not None:
                counts[cid] = max(counts.get(cid, 0), inc.complaint_count)
        return counts

    async def get_complaint_policy_context(
        self,
        complaint_id: str,
    ) -> ComplaintPolicyContext | None:
        decisions = await self._policy_repo.list_decisions_for_complaint(
            complaint_id, limit=1, offset=0
        )
        if not decisions:
            return None
        dec = decisions[0]
        return ComplaintPolicyContext(
            sla_days=dec.sla_days,
            department_code=(
                dec.selected_department.department_code
                if dec.selected_department is not None
                else None
            ),
            jurisdiction=dec.jurisdiction,
            taluka=dec.taluka,
            sensitive=dec.sensitive,
            requires_human_review=dec.requires_human_review,
        )
