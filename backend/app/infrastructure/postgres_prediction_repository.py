"""PostgreSQL repository implementation for Phase 7 predictive intelligence."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, desc, select, update
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.core.errors import ConflictError, NotFoundError, ServiceUnavailableError
from app.core.logging import APP_LOGGER_NAME
from app.database.engine import DatabaseManager
from app.database.tables import (
    complaint_sla_predictions_table,
    complaints_table,
    historical_cases_table,
    incident_complaints_table,
    incidents_table,
    policy_decisions_table,
    predictive_model_runs_table,
    proactive_recommendations_table,
)
from app.infrastructure.postgres_historical_repository import (
    _row_to_historical_case,
    _row_to_incident,
)
from app.infrastructure.postgres_repositories import _row_to_complaint
from app.interfaces.prediction import ComplaintPolicyContext
from app.models.complaint import ComplaintRecord
from app.models.historical import HistoricalCaseRecord, IncidentRecord
from app.models.prediction import (
    ModelDatasetOrigin,
    PredictionStatus,
    PredictiveModelRunRecord,
    ProactiveRecommendationRecord,
    RecommendationStatus,
    RecommendationTargetType,
    RecommendationType,
    RiskLevel,
    SLAPredictionRecord,
)

_pred_repo_logger = logging.getLogger(f"{APP_LOGGER_NAME}.prediction_repository")


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _row_to_model_run(row: RowMapping) -> PredictiveModelRunRecord:
    return PredictiveModelRunRecord(
        id=row["id"],
        model_version=str(row["model_version"]),
        model_family=str(row["model_family"]),
        feature_schema_version=str(row["feature_schema_version"]),
        training_dataset_version=str(row["training_dataset_version"]),
        dataset_origin=ModelDatasetOrigin(str(row["dataset_origin"])),
        is_experimental=bool(row["is_experimental"]),
        artifact_path=str(row["artifact_path"]) if row["artifact_path"] is not None else None,
        artifact_checksum_sha256=str(row["artifact_checksum_sha256"]),
        train_sample_count=int(row["train_sample_count"]),
        validation_sample_count=int(row["validation_sample_count"]),
        test_sample_count=int(row["test_sample_count"]),
        metrics=dict(row["metrics"] or {}),
        training_config=dict(row["training_config"] or {}),
        is_active=bool(row["is_active"]),
        trained_by=str(row["trained_by"]),
        created_at=_to_utc(row["created_at"]),
    )


def _row_to_sla_prediction(row: RowMapping) -> SLAPredictionRecord:
    return SLAPredictionRecord(
        id=row["id"],
        complaint_id=str(row["complaint_id"]),
        model_version=str(row["model_version"]),
        feature_schema_version=str(row["feature_schema_version"]),
        prediction_status=PredictionStatus(str(row["prediction_status"])),
        is_experimental=bool(row["is_experimental"]),
        is_already_overdue=bool(row["is_already_overdue"]),
        predicted_resolution_days=(
            float(row["predicted_resolution_days"])
            if row["predicted_resolution_days"] is not None
            else None
        ),
        sla_target_days=(
            float(row["sla_target_days"]) if row["sla_target_days"] is not None else None
        ),
        sla_breach_probability=(
            float(row["sla_breach_probability"])
            if row["sla_breach_probability"] is not None
            else None
        ),
        resolution_within_sla_probability=(
            float(row["resolution_within_sla_probability"])
            if row["resolution_within_sla_probability"] is not None
            else None
        ),
        estimated_delay_days=(
            float(row["estimated_delay_days"]) if row["estimated_delay_days"] is not None else None
        ),
        estimated_delay_range_min_days=(
            float(row["estimated_delay_range_min_days"])
            if row["estimated_delay_range_min_days"] is not None
            else None
        ),
        estimated_delay_range_max_days=(
            float(row["estimated_delay_range_max_days"])
            if row["estimated_delay_range_max_days"] is not None
            else None
        ),
        risk_level=RiskLevel(str(row["risk_level"])),
        contributing_factors=tuple(str(x) for x in (row["contributing_factors"] or [])),
        feature_snapshot=dict(row["feature_snapshot"] or {}),
        insufficient_data_reason=(
            str(row["insufficient_data_reason"])
            if row["insufficient_data_reason"] is not None
            else None
        ),
        requested_by_actor_id=str(row["requested_by_actor_id"]),
        prediction_timestamp=_to_utc(row["prediction_timestamp"]),
    )


def _row_to_recommendation(row: RowMapping) -> ProactiveRecommendationRecord:
    return ProactiveRecommendationRecord(
        recommendation_id=row["recommendation_id"],
        recommendation_type=RecommendationType(str(row["recommendation_type"])),
        target_type=RecommendationTargetType(str(row["target_type"])),
        target_id=str(row["target_id"]),
        complaint_id=str(row["complaint_id"]) if row["complaint_id"] is not None else None,
        department_code=(
            str(row["department_code"]) if row["department_code"] is not None else None
        ),
        incident_id=row["incident_id"],
        risk_level=RiskLevel(str(row["risk_level"])),
        title=str(row["title"]),
        reason=str(row["reason"]),
        supporting_evidence=dict(row["supporting_evidence"] or {}),
        requires_human_authorization=bool(row["requires_human_authorization"]),
        status=RecommendationStatus(str(row["status"])),
        reviewed_by_actor_id=(
            str(row["reviewed_by_actor_id"]) if row["reviewed_by_actor_id"] is not None else None
        ),
        review_notes=str(row["review_notes"]) if row["review_notes"] is not None else None,
        reviewed_at=_to_utc(row["reviewed_at"]) if row["reviewed_at"] is not None else None,
        source_component=str(row["source_component"]),
        model_version=str(row["model_version"]) if row["model_version"] is not None else None,
        created_at=_to_utc(row["created_at"]),
        updated_at=_to_utc(row["updated_at"]),
    )


class PostgreSQLPredictionRepository:
    """Durable PostgreSQL implementation for Phase 7 predictions and recommendations."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager

    async def save_model_run(
        self,
        record: PredictiveModelRunRecord,
        *,
        activate: bool = True,
    ) -> PredictiveModelRunRecord:
        try:
            async with self._db.session_scope() as (session, _):
                if activate:
                    await session.execute(
                        update(predictive_model_runs_table)
                        .where(predictive_model_runs_table.c.is_active.is_(True))
                        .values(is_active=False)
                    )
                stmt = (
                    predictive_model_runs_table.insert()
                    .values(
                        id=record.id,
                        model_version=record.model_version,
                        model_family=record.model_family,
                        feature_schema_version=record.feature_schema_version,
                        training_dataset_version=record.training_dataset_version,
                        dataset_origin=record.dataset_origin.value,
                        is_experimental=record.is_experimental,
                        artifact_path=record.artifact_path,
                        artifact_checksum_sha256=record.artifact_checksum_sha256,
                        train_sample_count=record.train_sample_count,
                        validation_sample_count=record.validation_sample_count,
                        test_sample_count=record.test_sample_count,
                        metrics=record.metrics,
                        training_config=record.training_config,
                        is_active=activate,
                        trained_by=record.trained_by,
                        created_at=record.created_at,
                    )
                    .returning(*predictive_model_runs_table.c)
                )
                row = (await session.execute(stmt)).mappings().one()
                return _row_to_model_run(row)
        except IntegrityError as exc:
            raise ConflictError(
                f"Model version '{record.model_version}' already exists.",
                code="duplicate_model_version",
            ) from exc
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _pred_repo_logger.error(
                "Failed saving model run metadata",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Prediction repository is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def get_active_model_run(self) -> PredictiveModelRunRecord | None:
        stmt = (
            select(predictive_model_runs_table)
            .where(predictive_model_runs_table.c.is_active.is_(True))
            .limit(1)
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                return _row_to_model_run(row) if row is not None else None
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise ServiceUnavailableError(
                "Failed retrieving active model run metadata.",
                code="database_unavailable",
            ) from exc

    async def list_model_runs(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> Sequence[PredictiveModelRunRecord]:
        stmt = (
            select(predictive_model_runs_table)
            .order_by(desc(predictive_model_runs_table.c.created_at))
            .limit(limit)
            .offset(offset)
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_model_run(r) for r in rows)
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise ServiceUnavailableError(
                "Failed listing model runs.",
                code="database_unavailable",
            ) from exc

    async def save_sla_prediction(
        self,
        prediction: SLAPredictionRecord,
    ) -> SLAPredictionRecord:
        stmt = (
            complaint_sla_predictions_table.insert()
            .values(
                id=prediction.id,
                complaint_id=prediction.complaint_id,
                model_version=prediction.model_version,
                feature_schema_version=prediction.feature_schema_version,
                prediction_status=prediction.prediction_status.value,
                is_experimental=prediction.is_experimental,
                is_already_overdue=prediction.is_already_overdue,
                predicted_resolution_days=prediction.predicted_resolution_days,
                sla_target_days=prediction.sla_target_days,
                sla_breach_probability=prediction.sla_breach_probability,
                resolution_within_sla_probability=prediction.resolution_within_sla_probability,
                estimated_delay_days=prediction.estimated_delay_days,
                estimated_delay_range_min_days=prediction.estimated_delay_range_min_days,
                estimated_delay_range_max_days=prediction.estimated_delay_range_max_days,
                risk_level=prediction.risk_level.value,
                contributing_factors=list(prediction.contributing_factors),
                feature_snapshot=prediction.feature_snapshot,
                insufficient_data_reason=prediction.insufficient_data_reason,
                requested_by_actor_id=prediction.requested_by_actor_id,
                prediction_timestamp=prediction.prediction_timestamp,
                created_at=prediction.prediction_timestamp,
            )
            .returning(*complaint_sla_predictions_table.c)
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one()
                return _row_to_sla_prediction(row)
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise ServiceUnavailableError(
                "Failed persisting SLA prediction log.",
                code="database_unavailable",
            ) from exc

    async def get_latest_prediction_for_complaint(
        self,
        complaint_id: str,
    ) -> SLAPredictionRecord | None:
        stmt = (
            select(complaint_sla_predictions_table)
            .where(complaint_sla_predictions_table.c.complaint_id == complaint_id)
            .order_by(desc(complaint_sla_predictions_table.c.prediction_timestamp))
            .limit(1)
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                return _row_to_sla_prediction(row) if row is not None else None
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise ServiceUnavailableError(
                "Failed querying SLA predictions.",
                code="database_unavailable",
            ) from exc

    async def list_recent_predictions(
        self,
        *,
        limit: int = 200,
    ) -> Sequence[SLAPredictionRecord]:
        stmt = (
            select(complaint_sla_predictions_table)
            .order_by(desc(complaint_sla_predictions_table.c.prediction_timestamp))
            .limit(limit)
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_sla_prediction(r) for r in rows)
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise ServiceUnavailableError(
                "Failed listing recent predictions.",
                code="database_unavailable",
            ) from exc

    async def create_recommendation(
        self,
        recommendation: ProactiveRecommendationRecord,
    ) -> ProactiveRecommendationRecord:
        stmt = (
            proactive_recommendations_table.insert()
            .values(
                recommendation_id=recommendation.recommendation_id,
                recommendation_type=recommendation.recommendation_type.value,
                target_type=recommendation.target_type.value,
                target_id=recommendation.target_id,
                complaint_id=recommendation.complaint_id,
                department_code=recommendation.department_code,
                incident_id=recommendation.incident_id,
                risk_level=recommendation.risk_level.value,
                title=recommendation.title,
                reason=recommendation.reason,
                supporting_evidence=recommendation.supporting_evidence,
                requires_human_authorization=recommendation.requires_human_authorization,
                status=recommendation.status.value,
                reviewed_by_actor_id=recommendation.reviewed_by_actor_id,
                review_notes=recommendation.review_notes,
                reviewed_at=recommendation.reviewed_at,
                source_component=recommendation.source_component,
                model_version=recommendation.model_version,
                created_at=recommendation.created_at,
                updated_at=recommendation.updated_at,
            )
            .returning(*proactive_recommendations_table.c)
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one()
                return _row_to_recommendation(row)
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise ServiceUnavailableError(
                "Failed persisting proactive recommendation.",
                code="database_unavailable",
            ) from exc

    async def get_recommendation(
        self,
        recommendation_id: UUID,
    ) -> ProactiveRecommendationRecord | None:
        stmt = select(proactive_recommendations_table).where(
            proactive_recommendations_table.c.recommendation_id == recommendation_id
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                return _row_to_recommendation(row) if row is not None else None
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise ServiceUnavailableError(
                "Failed fetching proactive recommendation.",
                code="database_unavailable",
            ) from exc

    async def find_pending_recommendation(
        self,
        *,
        recommendation_type: str,
        target_type: RecommendationTargetType,
        target_id: str,
    ) -> ProactiveRecommendationRecord | None:
        stmt = (
            select(proactive_recommendations_table)
            .where(
                and_(
                    proactive_recommendations_table.c.status
                    == RecommendationStatus.PENDING_REVIEW.value,
                    proactive_recommendations_table.c.recommendation_type == recommendation_type,
                    proactive_recommendations_table.c.target_type == target_type.value,
                    proactive_recommendations_table.c.target_id == target_id,
                )
            )
            .limit(1)
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                return _row_to_recommendation(row) if row is not None else None
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise ServiceUnavailableError(
                "Failed querying pending recommendation.",
                code="database_unavailable",
            ) from exc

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
        stmt = select(proactive_recommendations_table)
        conds = []
        if status is not None:
            conds.append(proactive_recommendations_table.c.status == status.value)
        if risk_level is not None:
            conds.append(proactive_recommendations_table.c.risk_level == risk_level.value)
        if target_type is not None:
            conds.append(proactive_recommendations_table.c.target_type == target_type.value)
        if department_code is not None:
            conds.append(
                proactive_recommendations_table.c.department_code == department_code.strip().lower()
            )
        if conds:
            stmt = stmt.where(and_(*conds))
        stmt = (
            stmt.order_by(desc(proactive_recommendations_table.c.created_at))
            .limit(limit)
            .offset(offset)
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_recommendation(r) for r in rows)
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise ServiceUnavailableError(
                "Failed listing recommendations.",
                code="database_unavailable",
            ) from exc

    async def review_recommendation(
        self,
        recommendation_id: UUID,
        *,
        new_status: RecommendationStatus,
        reviewed_by_actor_id: str,
        review_notes: str | None,
        reviewed_at: datetime,
    ) -> ProactiveRecommendationRecord:
        try:
            async with self._db.session_scope() as (session, _):
                existing = (
                    (
                        await session.execute(
                            select(proactive_recommendations_table).where(
                                proactive_recommendations_table.c.recommendation_id
                                == recommendation_id
                            )
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
                if existing is None:
                    raise NotFoundError(f"Recommendation '{recommendation_id}' was not found.")
                if str(existing["status"]) != RecommendationStatus.PENDING_REVIEW.value:
                    raise ConflictError(
                        f"Recommendation '{recommendation_id}' has already been reviewed "
                        f"({existing['status']}).",
                        code="recommendation_already_reviewed",
                    )
                stmt = (
                    update(proactive_recommendations_table)
                    .where(proactive_recommendations_table.c.recommendation_id == recommendation_id)
                    .values(
                        status=new_status.value,
                        reviewed_by_actor_id=reviewed_by_actor_id,
                        review_notes=review_notes,
                        reviewed_at=reviewed_at,
                        updated_at=reviewed_at,
                    )
                    .returning(*proactive_recommendations_table.c)
                )
                row = (await session.execute(stmt)).mappings().one()
                return _row_to_recommendation(row)
        except (NotFoundError, ConflictError):
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise ServiceUnavailableError(
                "Failed updating recommendation review decision.",
                code="database_unavailable",
            ) from exc

    async def list_all_complaints(self, *, limit: int = 2000) -> Sequence[ComplaintRecord]:
        stmt = (
            select(complaints_table)
            .order_by(desc(complaints_table.c.created_at), desc(complaints_table.c.id))
            .limit(limit)
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_complaint(r) for r in rows)
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise ServiceUnavailableError(
                "Failed querying complaints for prediction analytics.",
                code="database_unavailable",
            ) from exc

    async def list_all_historical_cases(
        self, *, limit: int = 5000
    ) -> Sequence[HistoricalCaseRecord]:
        stmt = (
            select(historical_cases_table)
            .order_by(desc(historical_cases_table.c.reported_at))
            .limit(limit)
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_historical_case(r) for r in rows)
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise ServiceUnavailableError(
                "Failed querying historical cases for prediction analytics.",
                code="database_unavailable",
            ) from exc

    async def list_all_incidents(self, *, limit: int = 1000) -> Sequence[IncidentRecord]:
        stmt = (
            select(incidents_table).order_by(desc(incidents_table.c.last_reported_at)).limit(limit)
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_incident(r) for r in rows)
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise ServiceUnavailableError(
                "Failed querying incidents for risk analytics.",
                code="database_unavailable",
            ) from exc

    async def get_complaint_incident_counts(self) -> dict[str, int]:
        stmt = select(
            incident_complaints_table.c.complaint_id,
            incidents_table.c.complaint_count,
        ).select_from(
            incident_complaints_table.join(
                incidents_table,
                incident_complaints_table.c.incident_id == incidents_table.c.incident_id,
            )
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                out: dict[str, int] = {}
                for r in rows:
                    cid = str(r["complaint_id"])
                    out[cid] = max(out.get(cid, 0), int(r["complaint_count"]))
                return out
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise ServiceUnavailableError(
                "Failed loading incident counts per complaint.",
                code="database_unavailable",
            ) from exc

    async def get_complaint_policy_context(
        self,
        complaint_id: str,
    ) -> ComplaintPolicyContext | None:
        stmt = (
            select(policy_decisions_table)
            .where(policy_decisions_table.c.complaint_id == complaint_id)
            .order_by(desc(policy_decisions_table.c.created_at))
            .limit(1)
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                if row is None:
                    return None
                raw_sel: Any = row["selected_department"]
                dept_code: str | None = None
                if isinstance(raw_sel, dict) and raw_sel.get("department_code"):
                    dept_code = str(raw_sel["department_code"])
                sla_raw = row["sla_days"]
                return ComplaintPolicyContext(
                    sla_days=int(sla_raw) if sla_raw is not None else None,
                    department_code=dept_code,
                    jurisdiction=str(row["jurisdiction"]) if row["jurisdiction"] else None,
                    taluka=str(row["taluka"]) if row["taluka"] else None,
                    sensitive=bool(row["sensitive"]),
                    requires_human_review=bool(row["requires_human_review"]),
                )
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise ServiceUnavailableError(
                "Failed loading policy context for SLA prediction.",
                code="database_unavailable",
            ) from exc
