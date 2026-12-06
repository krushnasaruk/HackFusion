"""PostgreSQL + pgvector persistence repository for Phase 6 historical intelligence."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, desc, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.core.errors import (
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    ValidationAppError,
)
from app.core.logging import APP_LOGGER_NAME
from app.database.engine import DatabaseManager
from app.database.tables import (
    PGVECTOR_EMBEDDING_DIMENSIONS,
    complaint_embeddings_table,
    complaints_table,
    duplicate_candidates_table,
    historical_case_embeddings_table,
    historical_cases_table,
    historical_imports_table,
    incident_complaints_table,
    incidents_table,
)
from app.infrastructure.postgres_repositories import _row_to_complaint
from app.interfaces.historical import (
    ComplaintVectorSearchHit,
    HistoricalImportApplyResult,
    VectorEmbeddingUpsert,
)
from app.interfaces.master_data import UpdateStrategy
from app.models.complaint import ComplaintRecord
from app.models.historical import (
    DuplicateCandidateRecord,
    DuplicateOutcome,
    DuplicateSignalBreakdown,
    HistoricalCaseRecord,
    HistoricalImportRecord,
    HistoricalVectorMatch,
    IncidentComplaintLink,
    IncidentRecord,
    IncidentRelationshipType,
    IncidentStatus,
    ResolutionStatus,
)

_hist_repo_logger = logging.getLogger(f"{APP_LOGGER_NAME}.historical_repository")


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _row_to_historical_case(row: RowMapping) -> HistoricalCaseRecord:
    raw = row["raw_record"]
    return HistoricalCaseRecord(
        id=row["id"],
        historical_case_id=str(row["historical_case_id"]),
        category_code=str(row["category_code"]),
        subcategory_code=(
            str(row["subcategory_code"]) if row["subcategory_code"] is not None else None
        ),
        description=str(row["description"]),
        summary=str(row["summary"]),
        locality=str(row["locality"]) if row["locality"] is not None else None,
        landmark=str(row["landmark"]) if row["landmark"] is not None else None,
        jurisdiction=str(row["jurisdiction"]),
        taluka=str(row["taluka"]) if row["taluka"] is not None else None,
        reported_at=_to_utc(row["reported_at"]),
        resolved_at=_to_utc(row["resolved_at"]) if row["resolved_at"] is not None else None,
        resolution_status=ResolutionStatus(str(row["resolution_status"])),
        resolution_summary=(
            str(row["resolution_summary"]) if row["resolution_summary"] is not None else None
        ),
        department_code=(
            str(row["department_code"]) if row["department_code"] is not None else None
        ),
        is_sensitive=bool(row["is_sensitive"]),
        source_type=str(row["source_type"]),
        is_synthetic=bool(row["is_synthetic"]),
        source_version=str(row["source_version"]),
        raw_record=dict(raw) if isinstance(raw, dict) else {},
        content_hash=str(row["content_hash"]),
        created_at=_to_utc(row["created_at"]),
        updated_at=_to_utc(row["updated_at"]),
    )


def _row_to_import_record(row: RowMapping) -> HistoricalImportRecord:
    return HistoricalImportRecord(
        id=row["id"],
        source_version=str(row["source_version"]),
        source_type=str(row["source_type"]),
        filename=str(row["filename"]) if row["filename"] is not None else None,
        checksum_sha256=str(row["checksum_sha256"]),
        total_rows=int(row["total_rows"]),
        inserted_rows=int(row["inserted_rows"]),
        updated_rows=int(row["updated_rows"]),
        skipped_rows=int(row["skipped_rows"]),
        update_strategy=str(row["update_strategy"]),
        imported_by=str(row["imported_by"]),
        created_at=_to_utc(row["created_at"]),
    )


def _row_to_incident(row: RowMapping) -> IncidentRecord:
    return IncidentRecord(
        incident_id=row["incident_id"],
        incident_reference=str(row["incident_reference"]),
        title=str(row["title"]),
        category_code=str(row["category_code"]),
        subcategory_code=(
            str(row["subcategory_code"]) if row["subcategory_code"] is not None else None
        ),
        jurisdiction=str(row["jurisdiction"]),
        taluka=str(row["taluka"]) if row["taluka"] is not None else None,
        locality=str(row["locality"]) if row["locality"] is not None else None,
        status=IncidentStatus(str(row["status"])),
        first_reported_at=_to_utc(row["first_reported_at"]),
        last_reported_at=_to_utc(row["last_reported_at"]),
        complaint_count=int(row["complaint_count"]),
        created_at=_to_utc(row["created_at"]),
        updated_at=_to_utc(row["updated_at"]),
    )


def _row_to_incident_link(row: RowMapping) -> IncidentComplaintLink:
    raw_sig = row["similarity_signals"]
    return IncidentComplaintLink(
        id=row["id"],
        incident_id=row["incident_id"],
        complaint_id=str(row["complaint_id"]),
        relationship_type=IncidentRelationshipType(str(row["relationship_type"])),
        similarity_score=(
            float(row["similarity_score"]) if row["similarity_score"] is not None else None
        ),
        similarity_signals=dict(raw_sig) if isinstance(raw_sig, dict) else {},
        linking_reason=str(row["linking_reason"]),
        linked_by_actor=str(row["linked_by_actor"]),
        linked_at=_to_utc(row["linked_at"]),
    )


def _row_to_duplicate_candidate(row: RowMapping) -> DuplicateCandidateRecord:
    sig = DuplicateSignalBreakdown.model_validate(row["signals"])
    outcome = DuplicateOutcome(str(row["outcome"]))
    return DuplicateCandidateRecord(
        id=row["id"],
        complaint_id=str(row["complaint_id"]),
        candidate_complaint_id=str(row["candidate_complaint_id"]),
        candidate_incident_id=row["candidate_incident_id"],
        outcome=outcome,
        candidate_score=float(row["candidate_score"]),
        signals=sig,
        explanation=str(row["explanation"]),
        requires_officer_review=True,
        detected_by_actor=str(row["detected_by_actor"]),
        created_at=_to_utc(row["created_at"]),
        updated_at=_to_utc(row["updated_at"]),
    )


class PostgreSQLHistoricalRepository:
    """Async PostgreSQL + pgvector implementation of HistoricalRepository."""

    def __init__(
        self,
        db_manager: DatabaseManager,
        *,
        schema_dimensions: int = PGVECTOR_EMBEDDING_DIMENSIONS,
    ) -> None:
        self._db = db_manager
        self._schema_dimensions = schema_dimensions

    def _validate_vector_dim(self, vector: Sequence[float]) -> list[float]:
        if len(vector) != self._schema_dimensions:
            raise ValidationAppError(
                f"Vector has {len(vector)} dimensions, expected PostgreSQL pgvector "
                f"dimension {self._schema_dimensions}.",
                code="embedding_dimension_mismatch",
            )
        return [float(x) for x in vector]

    async def get_import_by_source_version(
        self, source_version: str
    ) -> HistoricalImportRecord | None:
        stmt = select(historical_imports_table).where(
            historical_imports_table.c.source_version == source_version.strip()
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().first()
                return _row_to_import_record(row) if row is not None else None
        except SQLAlchemyError as exc:
            _hist_repo_logger.error(
                "PostgreSQL error fetching historical import batch",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Historical import repository is unavailable.",
                code="database_unavailable",
            ) from exc

    async def record_import_batch(self, record: HistoricalImportRecord) -> HistoricalImportRecord:
        stmt = pg_insert(historical_imports_table).values(
            id=record.id,
            source_version=record.source_version,
            source_type=record.source_type,
            filename=record.filename,
            checksum_sha256=record.checksum_sha256,
            total_rows=record.total_rows,
            inserted_rows=record.inserted_rows,
            updated_rows=record.updated_rows,
            skipped_rows=record.skipped_rows,
            update_strategy=record.update_strategy,
            imported_by=record.imported_by,
            created_at=record.created_at,
        )
        try:
            async with self._db.session_scope() as (session, _):
                await session.execute(stmt)
            return record
        except IntegrityError as exc:
            raise ConflictError(
                f"Historical import version '{record.source_version}' already exists.",
                code="duplicate_import_version",
            ) from exc
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to record historical import batch.",
                code="database_unavailable",
            ) from exc

    async def list_imports(
        self, *, limit: int = 50, offset: int = 0
    ) -> Sequence[HistoricalImportRecord]:
        stmt = (
            select(historical_imports_table)
            .order_by(desc(historical_imports_table.c.created_at))
            .limit(limit)
            .offset(offset)
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_import_record(r) for r in rows)
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to list historical import batches.",
                code="database_unavailable",
            ) from exc

    async def apply_historical_cases(
        self,
        cases: Sequence[HistoricalCaseRecord],
        *,
        strategy: UpdateStrategy,
        now: datetime,
    ) -> HistoricalImportApplyResult:
        if not cases:
            return HistoricalImportApplyResult(0, 0, 0, ())

        case_ids = [c.historical_case_id for c in cases]
        try:
            async with self._db.session_scope() as (session, _):
                existing_rows = (
                    (
                        await session.execute(
                            select(historical_cases_table.c.historical_case_id).where(
                                historical_cases_table.c.historical_case_id.in_(case_ids)
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                existing_set = set(existing_rows)

                inserted = 0
                updated = 0
                skipped = 0
                affected: list[str] = []

                to_insert: list[dict[str, Any]] = []
                to_update: list[HistoricalCaseRecord] = []

                for item in cases:
                    if item.historical_case_id not in existing_set:
                        to_insert.append(
                            {
                                "id": item.id,
                                "historical_case_id": item.historical_case_id,
                                "category_code": item.category_code,
                                "subcategory_code": item.subcategory_code,
                                "description": item.description,
                                "summary": item.summary,
                                "locality": item.locality,
                                "landmark": item.landmark,
                                "jurisdiction": item.jurisdiction,
                                "taluka": item.taluka,
                                "reported_at": item.reported_at,
                                "resolved_at": item.resolved_at,
                                "resolution_status": item.resolution_status.value,
                                "resolution_summary": item.resolution_summary,
                                "department_code": item.department_code,
                                "is_sensitive": item.is_sensitive,
                                "source_type": item.source_type,
                                "is_synthetic": item.is_synthetic,
                                "source_version": item.source_version,
                                "raw_record": item.raw_record,
                                "content_hash": item.content_hash,
                                "created_at": item.created_at,
                                "updated_at": item.updated_at,
                            }
                        )
                        inserted += 1
                        affected.append(item.historical_case_id)
                    elif strategy == "overwrite":
                        to_update.append(item)
                        updated += 1
                        affected.append(item.historical_case_id)
                    else:
                        skipped += 1

                chunk_size = 200
                for idx in range(0, len(to_insert), chunk_size):
                    await session.execute(
                        pg_insert(historical_cases_table).values(to_insert[idx : idx + chunk_size])
                    )

                for item in to_update:
                    await session.execute(
                        update(historical_cases_table)
                        .where(
                            historical_cases_table.c.historical_case_id == item.historical_case_id
                        )
                        .values(
                            category_code=item.category_code,
                            subcategory_code=item.subcategory_code,
                            description=item.description,
                            summary=item.summary,
                            locality=item.locality,
                            landmark=item.landmark,
                            jurisdiction=item.jurisdiction,
                            taluka=item.taluka,
                            reported_at=item.reported_at,
                            resolved_at=item.resolved_at,
                            resolution_status=item.resolution_status.value,
                            resolution_summary=item.resolution_summary,
                            department_code=item.department_code,
                            is_sensitive=item.is_sensitive,
                            source_type=item.source_type,
                            is_synthetic=item.is_synthetic,
                            source_version=item.source_version,
                            raw_record=item.raw_record,
                            content_hash=item.content_hash,
                            updated_at=now,
                        )
                    )

                return HistoricalImportApplyResult(
                    inserted_rows=inserted,
                    updated_rows=updated,
                    skipped_rows=skipped,
                    affected_case_ids=tuple(affected),
                )
        except IntegrityError as exc:
            raise ConflictError(
                "Historical cases import conflicted with database constraints.",
                code="historical_import_conflict",
            ) from exc
        except SQLAlchemyError as exc:
            _hist_repo_logger.error(
                "PostgreSQL error applying historical cases",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Historical persistence repository is unavailable.",
                code="database_unavailable",
            ) from exc

    async def get_historical_case(self, historical_case_id: str) -> HistoricalCaseRecord | None:
        stmt = select(historical_cases_table).where(
            historical_cases_table.c.historical_case_id == historical_case_id.strip()
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().first()
                return _row_to_historical_case(row) if row is not None else None
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Historical lookup failed due to database error.",
                code="database_unavailable",
            ) from exc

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
        conditions = []
        if category_code is not None:
            conditions.append(historical_cases_table.c.category_code == category_code)
        if jurisdiction is not None:
            conditions.append(
                func.lower(historical_cases_table.c.jurisdiction) == jurisdiction.lower()
            )
        if resolution_status is not None:
            conditions.append(historical_cases_table.c.resolution_status == resolution_status.value)
        if department_code is not None:
            conditions.append(
                func.lower(historical_cases_table.c.department_code)
                == department_code.strip().lower()
            )

        stmt = select(historical_cases_table)
        if conditions:
            stmt = stmt.where(and_(*conditions))
        stmt = stmt.order_by(desc(historical_cases_table.c.reported_at)).limit(limit).offset(offset)
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_historical_case(r) for r in rows)
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to list historical cases.",
                code="database_unavailable",
            ) from exc

    async def count_historical_cases(self) -> int:
        stmt = select(func.count()).select_from(historical_cases_table)
        try:
            async with self._db.session_scope() as (session, _):
                val = (await session.execute(stmt)).scalar_one()
                return int(val)
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to count historical cases.",
                code="database_unavailable",
            ) from exc

    async def get_historical_embedding_hashes(self) -> dict[str, tuple[str, str]]:
        stmt = select(
            historical_case_embeddings_table.c.historical_case_id,
            historical_case_embeddings_table.c.content_hash,
            historical_case_embeddings_table.c.embedding_model,
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).all()
                return {str(r[0]): (str(r[1]), str(r[2])) for r in rows}
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to inspect historical embedding hashes.",
                code="database_unavailable",
            ) from exc

    async def upsert_historical_embeddings(
        self,
        items: Sequence[VectorEmbeddingUpsert],
    ) -> int:
        if not items:
            return 0
        payloads: list[dict[str, Any]] = []
        for item in items:
            vec = self._validate_vector_dim(item.vector)
            payloads.append(
                {
                    "id": uuid4(),
                    "historical_case_id": item.target_id,
                    "embedding": vec,
                    "embedding_model": item.embedding_model,
                    "embedding_dimensions": item.embedding_dimensions,
                    "content_hash": item.content_hash,
                    "created_at": item.updated_at,
                    "updated_at": item.updated_at,
                }
            )
        try:
            async with self._db.session_scope() as (session, _):
                chunk_size = 100
                for idx in range(0, len(payloads), chunk_size):
                    chunk = payloads[idx : idx + chunk_size]
                    insert_stmt = pg_insert(historical_case_embeddings_table).values(chunk)
                    upsert_stmt = insert_stmt.on_conflict_do_update(
                        index_elements=[historical_case_embeddings_table.c.historical_case_id],
                        set_={
                            "embedding": insert_stmt.excluded.embedding,
                            "embedding_model": insert_stmt.excluded.embedding_model,
                            "embedding_dimensions": insert_stmt.excluded.embedding_dimensions,
                            "content_hash": insert_stmt.excluded.content_hash,
                            "updated_at": insert_stmt.excluded.updated_at,
                        },
                    )
                    await session.execute(upsert_stmt)
            return len(payloads)
        except SQLAlchemyError as exc:
            _hist_repo_logger.error(
                "PostgreSQL pgvector upsert failed for historical embeddings",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Failed to store historical pgvector embeddings.",
                code="database_unavailable",
            ) from exc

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
        vec = self._validate_vector_dim(query_vector)
        distance_expr = historical_case_embeddings_table.c.embedding.cosine_distance(vec)
        similarity_expr = (1.0 - distance_expr).label("similarity_score")

        conditions = []
        if category_code is not None:
            conditions.append(historical_cases_table.c.category_code == category_code)
        if jurisdiction is not None:
            conditions.append(
                func.lower(historical_cases_table.c.jurisdiction) == jurisdiction.lower()
            )
        if resolution_status is not None:
            conditions.append(historical_cases_table.c.resolution_status == resolution_status.value)
        if department_code is not None:
            conditions.append(
                func.lower(historical_cases_table.c.department_code)
                == department_code.strip().lower()
            )

        stmt = select(
            historical_cases_table, similarity_expr, distance_expr.label("distance")
        ).select_from(
            historical_case_embeddings_table.join(
                historical_cases_table,
                historical_case_embeddings_table.c.historical_case_id
                == historical_cases_table.c.historical_case_id,
            )
        )
        if conditions:
            stmt = stmt.where(and_(*conditions))
        stmt = stmt.order_by(distance_expr.asc()).limit(limit)

        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                results: list[HistoricalVectorMatch] = []
                for row in rows:
                    sim = max(0.0, min(1.0, float(row["similarity_score"])))
                    if sim < min_similarity:
                        continue
                    dist = max(0.0, float(row["distance"]))
                    results.append(
                        HistoricalVectorMatch(
                            record=_row_to_historical_case(row),
                            similarity_score=round(sim, 6),
                            distance=round(dist, 6),
                        )
                    )
                return tuple(results)
        except SQLAlchemyError as exc:
            _hist_repo_logger.error(
                "PostgreSQL pgvector similarity query failed",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "pgvector historical similarity query failed.",
                code="database_unavailable",
            ) from exc

    async def get_complaint_embedding(
        self, complaint_id: str
    ) -> tuple[tuple[float, ...], str, str] | None:
        stmt = select(
            complaint_embeddings_table.c.embedding,
            complaint_embeddings_table.c.embedding_model,
            complaint_embeddings_table.c.content_hash,
        ).where(complaint_embeddings_table.c.complaint_id == complaint_id)
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).first()
                if row is None:
                    return None
                raw_vec = tuple(float(v) for v in row[0])
                return raw_vec, str(row[1]), str(row[2])
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to fetch complaint embedding.",
                code="database_unavailable",
            ) from exc

    async def list_complaint_embedding_versions(
        self, complaint_ids: Sequence[str] | None = None
    ) -> dict[str, tuple[str, str]]:
        stmt = select(
            complaint_embeddings_table.c.complaint_id,
            complaint_embeddings_table.c.embedding_model,
            complaint_embeddings_table.c.content_hash,
        )
        if complaint_ids is not None:
            cleaned = [c.strip().upper() for c in complaint_ids if c.strip()]
            if not cleaned:
                return {}
            stmt = stmt.where(complaint_embeddings_table.c.complaint_id.in_(cleaned))
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).all()
                return {str(r[0]): (str(r[1]), str(r[2])) for r in rows}
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to list complaint embedding versions.",
                code="database_unavailable",
            ) from exc

    async def upsert_complaint_embeddings(
        self,
        items: Sequence[VectorEmbeddingUpsert],
    ) -> int:
        if not items:
            return 0
        payloads: list[dict[str, Any]] = []
        for item in items:
            vec = self._validate_vector_dim(item.vector)
            payloads.append(
                {
                    "id": uuid4(),
                    "complaint_id": item.target_id,
                    "embedding": vec,
                    "embedding_model": item.embedding_model,
                    "embedding_dimensions": item.embedding_dimensions,
                    "content_hash": item.content_hash,
                    "created_at": item.updated_at,
                    "updated_at": item.updated_at,
                }
            )
        try:
            async with self._db.session_scope() as (session, _):
                insert_stmt = pg_insert(complaint_embeddings_table).values(payloads)
                upsert_stmt = insert_stmt.on_conflict_do_update(
                    index_elements=[complaint_embeddings_table.c.complaint_id],
                    set_={
                        "embedding": insert_stmt.excluded.embedding,
                        "embedding_model": insert_stmt.excluded.embedding_model,
                        "embedding_dimensions": insert_stmt.excluded.embedding_dimensions,
                        "content_hash": insert_stmt.excluded.content_hash,
                        "updated_at": insert_stmt.excluded.updated_at,
                    },
                )
                await session.execute(upsert_stmt)
            return len(payloads)
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to store complaint pgvector embeddings.",
                code="database_unavailable",
            ) from exc

    async def search_similar_complaints(
        self,
        query_vector: tuple[float, ...],
        *,
        exclude_complaint_id: str | None = None,
        limit: int = 20,
        min_similarity: float = 0.0,
    ) -> Sequence[ComplaintVectorSearchHit]:
        vec = self._validate_vector_dim(query_vector)
        distance_expr = complaint_embeddings_table.c.embedding.cosine_distance(vec)
        similarity_expr = (1.0 - distance_expr).label("similarity_score")

        stmt = select(
            complaints_table, similarity_expr, distance_expr.label("distance")
        ).select_from(
            complaint_embeddings_table.join(
                complaints_table,
                complaint_embeddings_table.c.complaint_id == complaints_table.c.complaint_id,
            )
        )
        if exclude_complaint_id is not None:
            stmt = stmt.where(complaints_table.c.complaint_id != exclude_complaint_id)
        stmt = stmt.order_by(distance_expr.asc()).limit(limit)

        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                hits: list[ComplaintVectorSearchHit] = []
                for row in rows:
                    sim = max(0.0, min(1.0, float(row["similarity_score"])))
                    if sim < min_similarity:
                        continue
                    dist = max(0.0, float(row["distance"]))
                    hits.append(
                        ComplaintVectorSearchHit(
                            complaint=_row_to_complaint(row),
                            similarity_score=round(sim, 6),
                            distance=round(dist, 6),
                        )
                    )
                return tuple(hits)
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "pgvector complaint similarity query failed.",
                code="database_unavailable",
            ) from exc

    async def list_complaints_for_indexing(
        self, *, limit: int = 500, offset: int = 0
    ) -> Sequence[ComplaintRecord]:
        stmt = (
            select(complaints_table)
            .order_by(complaints_table.c.created_at.asc())
            .limit(limit)
            .offset(offset)
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_complaint(r) for r in rows)
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to list complaints for indexing.",
                code="database_unavailable",
            ) from exc

    async def get_embedding_coverage(
        self, *, expected_model: str
    ) -> tuple[int, int, int, int, int]:
        try:
            async with self._db.session_scope() as (session, _):
                hist_total = int(
                    (
                        await session.execute(
                            select(func.count()).select_from(historical_cases_table)
                        )
                    ).scalar_one()
                )
                hist_emb = int(
                    (
                        await session.execute(
                            select(func.count()).select_from(historical_case_embeddings_table)
                        )
                    ).scalar_one()
                )
                comp_total = int(
                    (
                        await session.execute(select(func.count()).select_from(complaints_table))
                    ).scalar_one()
                )
                comp_emb = int(
                    (
                        await session.execute(
                            select(func.count()).select_from(complaint_embeddings_table)
                        )
                    ).scalar_one()
                )
                mismatch_hist = int(
                    (
                        await session.execute(
                            select(func.count())
                            .select_from(historical_case_embeddings_table)
                            .where(
                                historical_case_embeddings_table.c.embedding_model != expected_model
                            )
                        )
                    ).scalar_one()
                )
                mismatch_comp = int(
                    (
                        await session.execute(
                            select(func.count())
                            .select_from(complaint_embeddings_table)
                            .where(complaint_embeddings_table.c.embedding_model != expected_model)
                        )
                    ).scalar_one()
                )
                return hist_total, hist_emb, comp_total, comp_emb, mismatch_hist + mismatch_comp
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to read pgvector embedding coverage metrics.",
                code="database_unavailable",
            ) from exc

    async def save_duplicate_candidates(
        self,
        complaint_id: str,
        candidates: Sequence[DuplicateCandidateRecord],
    ) -> None:
        try:
            async with self._db.session_scope() as (session, _):
                await session.execute(
                    delete(duplicate_candidates_table).where(
                        duplicate_candidates_table.c.complaint_id == complaint_id
                    )
                )
                if candidates:
                    rows = [
                        {
                            "id": c.id,
                            "complaint_id": c.complaint_id,
                            "candidate_complaint_id": c.candidate_complaint_id,
                            "candidate_incident_id": c.candidate_incident_id,
                            "outcome": c.outcome.value,
                            "candidate_score": c.candidate_score,
                            "signals": c.signals.model_dump(mode="json"),
                            "explanation": c.explanation,
                            "detected_by_actor": c.detected_by_actor,
                            "created_at": c.created_at,
                            "updated_at": c.updated_at,
                        }
                        for c in candidates
                    ]
                    await session.execute(pg_insert(duplicate_candidates_table).values(rows))
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to persist duplicate detection candidates.",
                code="database_unavailable",
            ) from exc

    async def list_duplicate_candidates(
        self, complaint_id: str
    ) -> Sequence[DuplicateCandidateRecord]:
        stmt = (
            select(duplicate_candidates_table)
            .where(duplicate_candidates_table.c.complaint_id == complaint_id)
            .order_by(desc(duplicate_candidates_table.c.candidate_score))
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_duplicate_candidate(r) for r in rows)
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to fetch duplicate candidates.",
                code="database_unavailable",
            ) from exc

    async def create_incident(self, incident: IncidentRecord) -> IncidentRecord:
        stmt = pg_insert(incidents_table).values(
            incident_id=incident.incident_id,
            incident_reference=incident.incident_reference,
            title=incident.title,
            category_code=incident.category_code,
            subcategory_code=incident.subcategory_code,
            jurisdiction=incident.jurisdiction,
            taluka=incident.taluka,
            locality=incident.locality,
            status=incident.status.value,
            first_reported_at=incident.first_reported_at,
            last_reported_at=incident.last_reported_at,
            complaint_count=incident.complaint_count,
            created_at=incident.created_at,
            updated_at=incident.updated_at,
        )
        try:
            async with self._db.session_scope() as (session, _):
                await session.execute(stmt)
            return incident
        except IntegrityError as exc:
            raise ConflictError(
                f"Incident '{incident.incident_reference}' already exists.",
                code="duplicate_incident",
            ) from exc
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to create incident record.",
                code="database_unavailable",
            ) from exc

    async def get_incident(self, incident_id: UUID) -> IncidentRecord | None:
        stmt = select(incidents_table).where(incidents_table.c.incident_id == incident_id)
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().first()
                return _row_to_incident(row) if row is not None else None
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to fetch incident record.",
                code="database_unavailable",
            ) from exc

    async def list_incidents(
        self,
        *,
        status: IncidentStatus | None = None,
        category_code: str | None = None,
        jurisdiction: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Sequence[IncidentRecord]:
        conditions = []
        if status is not None:
            conditions.append(incidents_table.c.status == status.value)
        if category_code is not None:
            conditions.append(incidents_table.c.category_code == category_code)
        if jurisdiction is not None:
            conditions.append(func.lower(incidents_table.c.jurisdiction) == jurisdiction.lower())
        stmt = select(incidents_table)
        if conditions:
            stmt = stmt.where(and_(*conditions))
        stmt = stmt.order_by(desc(incidents_table.c.last_reported_at)).limit(limit).offset(offset)
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_incident(r) for r in rows)
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to list incidents.",
                code="database_unavailable",
            ) from exc

    async def find_matching_open_incident(
        self,
        *,
        category_code: str,
        jurisdiction: str,
        locality: str | None,
    ) -> IncidentRecord | None:
        conditions = [
            incidents_table.c.status.in_(
                [IncidentStatus.OPEN.value, IncidentStatus.MONITORING.value]
            ),
            incidents_table.c.category_code == category_code,
            func.lower(incidents_table.c.jurisdiction) == jurisdiction.lower(),
        ]
        if locality:
            conditions.append(func.lower(incidents_table.c.locality) == locality.lower())
        else:
            conditions.append(incidents_table.c.locality.is_(None))
        stmt = (
            select(incidents_table)
            .where(and_(*conditions))
            .order_by(desc(incidents_table.c.last_reported_at))
            .limit(1)
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().first()
                return _row_to_incident(row) if row is not None else None
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to look up matching incident.",
                code="database_unavailable",
            ) from exc

    async def link_complaint_to_incident(
        self,
        link: IncidentComplaintLink,
        *,
        complaint_reported_at: datetime,
        now: datetime,
    ) -> IncidentComplaintLink:
        try:
            async with self._db.session_scope() as (session, _):
                inc_row = (
                    (
                        await session.execute(
                            select(incidents_table).where(
                                incidents_table.c.incident_id == link.incident_id
                            )
                        )
                    )
                    .mappings()
                    .first()
                )
                if inc_row is None:
                    raise NotFoundError(f"Incident '{link.incident_id}' not found.")

                await session.execute(
                    pg_insert(incident_complaints_table).values(
                        id=link.id,
                        incident_id=link.incident_id,
                        complaint_id=link.complaint_id,
                        relationship_type=link.relationship_type.value,
                        similarity_score=link.similarity_score,
                        similarity_signals=link.similarity_signals,
                        linking_reason=link.linking_reason,
                        linked_by_actor=link.linked_by_actor,
                        linked_at=link.linked_at,
                    )
                )
                new_count = int(
                    (
                        await session.execute(
                            select(func.count())
                            .select_from(incident_complaints_table)
                            .where(incident_complaints_table.c.incident_id == link.incident_id)
                        )
                    ).scalar_one()
                )
                existing_first = _to_utc(inc_row["first_reported_at"])
                existing_last = _to_utc(inc_row["last_reported_at"])
                await session.execute(
                    update(incidents_table)
                    .where(incidents_table.c.incident_id == link.incident_id)
                    .values(
                        complaint_count=new_count,
                        first_reported_at=min(existing_first, complaint_reported_at),
                        last_reported_at=max(existing_last, complaint_reported_at),
                        updated_at=now,
                    )
                )
            return link
        except NotFoundError:
            raise
        except IntegrityError as exc:
            raise ConflictError(
                f"Complaint '{link.complaint_id}' is already linked to incident "
                f"'{link.incident_id}'.",
                code="duplicate_incident_link",
            ) from exc
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to link complaint to incident.",
                code="database_unavailable",
            ) from exc

    async def unlink_complaint_from_incident(
        self,
        *,
        incident_id: UUID,
        complaint_id: str,
        now: datetime,
    ) -> bool:
        try:
            async with self._db.session_scope() as (session, _):
                res = await session.execute(
                    delete(incident_complaints_table).where(
                        and_(
                            incident_complaints_table.c.incident_id == incident_id,
                            incident_complaints_table.c.complaint_id == complaint_id,
                        )
                    )
                )
                deleted_count = int(getattr(res, "rowcount", 0) or 0)
                if deleted_count == 0:
                    return False
                new_count = int(
                    (
                        await session.execute(
                            select(func.count())
                            .select_from(incident_complaints_table)
                            .where(incident_complaints_table.c.incident_id == incident_id)
                        )
                    ).scalar_one()
                )
                await session.execute(
                    update(incidents_table)
                    .where(incidents_table.c.incident_id == incident_id)
                    .values(complaint_count=new_count, updated_at=now)
                )
                return True
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to unlink complaint from incident.",
                code="database_unavailable",
            ) from exc

    async def list_incident_complaints(
        self, incident_id: UUID
    ) -> Sequence[tuple[IncidentComplaintLink, ComplaintRecord]]:
        stmt = (
            select(incident_complaints_table, complaints_table)
            .select_from(
                incident_complaints_table.join(
                    complaints_table,
                    incident_complaints_table.c.complaint_id == complaints_table.c.complaint_id,
                )
            )
            .where(incident_complaints_table.c.incident_id == incident_id)
            .order_by(incident_complaints_table.c.linked_at.asc())
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple((_row_to_incident_link(r), _row_to_complaint(r)) for r in rows)
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to list complaints linked to incident.",
                code="database_unavailable",
            ) from exc

    async def list_incidents_for_complaint(self, complaint_id: str) -> Sequence[IncidentRecord]:
        cleaned = complaint_id.strip().upper()
        stmt = (
            select(incidents_table)
            .select_from(
                incident_complaints_table.join(
                    incidents_table,
                    incident_complaints_table.c.incident_id == incidents_table.c.incident_id,
                )
            )
            .where(incident_complaints_table.c.complaint_id == cleaned)
            .order_by(desc(incidents_table.c.last_reported_at))
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_incident(r) for r in rows)
        except SQLAlchemyError as exc:
            raise ServiceUnavailableError(
                "Failed to list incidents linked to complaint.",
                code="database_unavailable",
            ) from exc
