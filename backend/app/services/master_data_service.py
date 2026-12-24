"""Reusable master-data query and transactional CSV import service."""

from __future__ import annotations

import logging
from uuid import UUID

from app.core.config import Settings
from app.core.errors import NotFoundError, ValidationAppError
from app.core.logging import APP_LOGGER_NAME
from app.database.engine import NoOpTransactionManager, TransactionManager
from app.interfaces.audit import AuditSink
from app.interfaces.clock import Clock
from app.interfaces.complaint import CategoryRepository
from app.interfaces.master_data import MasterDataRepository, UpdateStrategy
from app.master_data.csv_importer import ParsedMasterDataBatch, parse_master_data_csvs
from app.models.audit import AuditEntry
from app.models.enums import ActorType, Language
from app.models.master_data import (
    CategoryDepartmentMappingRecord,
    DepartmentRecord,
    GrievanceCategoryRecord,
    categories_equal,
    departments_equal,
)
from app.schemas.master_data import (
    CategoryDetailResponse,
    CategoryItemResponse,
    CategoryListResponse,
    CategoryMappingSummary,
    CsvValidationErrorItem,
    DepartmentItemResponse,
    DepartmentListResponse,
    MasterDataImportRequest,
    MasterDataImportSummary,
)

_master_logger = logging.getLogger(f"{APP_LOGGER_NAME}.master_data")


class MasterDataService:
    """Service coordinating institutional master-data lookups and CSV ingestion."""

    def __init__(
        self,
        *,
        master_repo: MasterDataRepository,
        legacy_category_repo: CategoryRepository,
        audit_sink: AuditSink,
        clock: Clock,
        settings: Settings,
        transaction_manager: TransactionManager | None = None,
    ) -> None:
        self._master_repo = master_repo
        self._legacy_repo = legacy_category_repo
        self._audit_sink = audit_sink
        self._clock = clock
        self._settings = settings
        self._tx = (
            transaction_manager if transaction_manager is not None else NoOpTransactionManager()
        )

    async def list_categories(
        self,
        *,
        include_inactive: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> CategoryListResponse:
        """List authoritative categories if imported, else temporary fallback categories."""
        if limit < 1 or limit > 200 or offset < 0:
            raise ValidationAppError(
                "Pagination bounds must satisfy 1 <= limit <= 200, offset >= 0."
            )

        if await self._master_repo.has_authoritative_categories():
            rows = await self._master_repo.list_grievance_categories(
                active_only=not include_inactive,
                limit=limit + 1,
                offset=offset,
            )
            has_more = len(rows) > limit
            items = [CategoryItemResponse.from_master_record(item) for item in rows[:limit]]
            return CategoryListResponse(items=items, limit=limit, offset=offset, has_more=has_more)

        legacy = list(await self._legacy_repo.list_categories())
        sliced = legacy[offset : offset + limit + 1]
        has_more = len(sliced) > limit
        items = [
            CategoryItemResponse(
                category_code=cat.code,
                category_name=cat.label_for(Language.EN),
                labels=cat.labels,
                subcategory_code=None,
                subcategory_name=None,
                description=(
                    "Temporary Phase 2 fallback category awaiting institutional CSV import."
                ),
                is_sensitive=None,
                requires_identity_hiding=None,
                requires_human_review=True,
                auto_resolution_allowed=False,
                default_sla_days=None,
                is_active=True,
                is_temporary=True,
                source_version="temporary-phase2",
            )
            for cat in sliced[:limit]
        ]
        return CategoryListResponse(items=items, limit=limit, offset=offset, has_more=has_more)

    async def get_category_detail(
        self,
        category_code: str,
        *,
        include_inactive: bool = False,
    ) -> CategoryDetailResponse:
        """Fetch category details and deterministic department mappings by code."""
        rows = await self._master_repo.list_by_category_code(
            category_code,
            active_only=not include_inactive,
        )
        if rows:
            mappings_out: list[CategoryMappingSummary] = []
            for row in rows:
                pairs = await self._master_repo.list_mappings_for_category(
                    row.id,
                    active_only=not include_inactive,
                )
                for mapping, dept in pairs:
                    mappings_out.append(CategoryMappingSummary.from_pair(mapping, dept))
            return CategoryDetailResponse(
                items=[CategoryItemResponse.from_master_record(r) for r in rows],
                mappings=mappings_out,
            )

        legacy = await self._legacy_repo.get_by_code(category_code)
        if legacy is not None:
            return CategoryDetailResponse(
                items=[
                    CategoryItemResponse(
                        category_code=legacy.code,
                        category_name=legacy.label_for(Language.EN),
                        labels=legacy.labels,
                        subcategory_code=None,
                        subcategory_name=None,
                        description=(
                            "Temporary Phase 2 fallback category awaiting institutional CSV import."
                        ),
                        is_sensitive=None,
                        requires_identity_hiding=None,
                        requires_human_review=True,
                        auto_resolution_allowed=False,
                        default_sla_days=None,
                        is_active=True,
                        is_temporary=True,
                        source_version="temporary-phase2",
                    )
                ],
                mappings=[],
            )
        raise NotFoundError(f"Category '{category_code}' was not found.")

    async def list_departments(
        self,
        *,
        jurisdiction: str | None = None,
        taluka: str | None = None,
        include_inactive: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> DepartmentListResponse:
        """List departments filtered optionally by jurisdiction and taluka."""
        if limit < 1 or limit > 200 or offset < 0:
            raise ValidationAppError(
                "Pagination bounds must satisfy 1 <= limit <= 200, offset >= 0."
            )
        rows = await self._master_repo.list_departments(
            jurisdiction=jurisdiction,
            taluka=taluka,
            active_only=not include_inactive,
            limit=limit + 1,
            offset=offset,
        )
        has_more = len(rows) > limit
        return DepartmentListResponse(
            items=[DepartmentItemResponse.from_record(row) for row in rows[:limit]],
            limit=limit,
            offset=offset,
            has_more=has_more,
        )

    async def get_department(self, department_code: str) -> DepartmentItemResponse:
        """Fetch a single department by normalized code."""
        dept = await self._master_repo.get_department(department_code, active_only=False)
        if dept is None:
            raise NotFoundError(f"Department '{department_code}' was not found.")
        return DepartmentItemResponse.from_record(dept)

    async def validate_or_import(
        self,
        payload: MasterDataImportRequest,
        *,
        actor_id: str,
        force_dry_run: bool = False,
        request_id: str | None = None,
    ) -> MasterDataImportSummary:
        """Validate CSV datasets and optionally persist them inside one transaction."""
        is_dry_run = force_dry_run or payload.dry_run
        source_version = payload.source_version.strip()
        if not source_version:
            raise ValidationAppError("source_version cannot be empty.", code="invalid_version")

        max_rows = self._settings.master_data_import_max_rows
        existing_depts_list = await self._master_repo.list_departments(
            active_only=False,
            limit=max_rows,
            offset=0,
        )
        existing_cats_list = await self._master_repo.list_grievance_categories(
            active_only=False,
            limit=max_rows,
            offset=0,
        )
        existing_dept_ids: dict[str, UUID] = {d.department_code: d.id for d in existing_depts_list}
        existing_cat_ids: dict[tuple[str, str], UUID] = {
            (c.category_code, c.subcategory_code or ""): c.id for c in existing_cats_list
        }

        now = self._clock.now_utc()
        batch = parse_master_data_csvs(
            departments_csv=payload.departments_csv,
            categories_csv=payload.categories_csv,
            mappings_csv=payload.mappings_csv,
            source_version=source_version,
            now=now,
            max_file_size=self._settings.master_data_import_max_file_size,
            max_rows=max_rows,
            existing_departments=existing_dept_ids,
            existing_categories=existing_cat_ids,
        )

        if not batch.is_valid:
            if not is_dry_run:
                raise ValidationAppError(
                    "CSV master-data validation failed; no records were imported.",
                    code="master_data_validation_failed",
                    details={"error_count": len(batch.errors)},
                )
            return MasterDataImportSummary(
                valid=False,
                dry_run=True,
                applied=False,
                source_version=source_version,
                update_strategy=payload.update_strategy,
                departments_parsed=batch.departments_parsed,
                categories_parsed=batch.categories_parsed,
                mappings_parsed=batch.mappings_parsed,
                errors=list(batch.errors),
            )

        if is_dry_run:
            existing_maps: dict[tuple[UUID, UUID], CategoryDepartmentMappingRecord] = {}
            for cat_id in {m.category_id for m in batch.mappings}:
                if cat_id in existing_cat_ids.values():
                    for cur_m, _ in await self._master_repo.list_mappings_for_category(
                        cat_id, active_only=False
                    ):
                        existing_maps[(cur_m.category_id, cur_m.department_id)] = cur_m
            return self._build_dry_run_summary(
                batch=batch,
                existing_depts={d.department_code: d for d in existing_depts_list},
                existing_cats={
                    (c.category_code, c.subcategory_code or ""): c for c in existing_cats_list
                },
                existing_maps=existing_maps,
                source_version=source_version,
                update_strategy=payload.update_strategy,
            )

        async with self._tx.transaction():
            applied = await self._master_repo.apply_import_batch(
                departments=batch.departments,
                categories=batch.categories,
                mappings=batch.mappings,
                update_strategy=payload.update_strategy,
                now=now,
            )
            await self._audit_sink.record(
                AuditEntry(
                    actor_type=ActorType.USER,
                    actor_id=actor_id,
                    action="master_data_imported",
                    timestamp=now,
                    request_id=request_id,
                    metadata={
                        "source_version": source_version,
                        "update_strategy": payload.update_strategy,
                        "departments_created": applied.departments_created,
                        "departments_updated": applied.departments_updated,
                        "departments_unchanged": applied.departments_unchanged,
                        "categories_created": applied.categories_created,
                        "categories_updated": applied.categories_updated,
                        "categories_unchanged": applied.categories_unchanged,
                        "mappings_created": applied.mappings_created,
                        "mappings_updated": applied.mappings_updated,
                        "mappings_unchanged": applied.mappings_unchanged,
                    },
                )
            )

        _master_logger.info(
            "Imported institutional master data batch",
            extra={
                "context": {
                    "source_version": source_version,
                    "categories_created": applied.categories_created,
                    "departments_created": applied.departments_created,
                }
            },
        )
        return MasterDataImportSummary(
            valid=True,
            dry_run=False,
            applied=True,
            source_version=source_version,
            update_strategy=payload.update_strategy,
            departments_parsed=batch.departments_parsed,
            categories_parsed=batch.categories_parsed,
            mappings_parsed=batch.mappings_parsed,
            departments_created=applied.departments_created,
            departments_updated=applied.departments_updated,
            departments_unchanged=applied.departments_unchanged,
            categories_created=applied.categories_created,
            categories_updated=applied.categories_updated,
            categories_unchanged=applied.categories_unchanged,
            mappings_created=applied.mappings_created,
            mappings_updated=applied.mappings_updated,
            mappings_unchanged=applied.mappings_unchanged,
            errors=[],
        )

    def _build_dry_run_summary(
        self,
        *,
        batch: ParsedMasterDataBatch,
        existing_depts: dict[str, DepartmentRecord],
        existing_cats: dict[tuple[str, str], GrievanceCategoryRecord],
        existing_maps: dict[tuple[UUID, UUID], CategoryDepartmentMappingRecord],
        source_version: str,
        update_strategy: UpdateStrategy,
    ) -> MasterDataImportSummary:
        errors: list[CsvValidationErrorItem] = []
        d_created = d_updated = d_unchanged = 0
        for dept in batch.departments:
            cur_d = existing_depts.get(dept.department_code)
            if cur_d is None:
                d_created += 1
            elif departments_equal(cur_d, dept):
                d_unchanged += 1
            elif update_strategy == "preserve_existing":
                errors.append(
                    CsvValidationErrorItem(
                        dataset="departments",
                        row_number=0,
                        field="department_code",
                        message=(
                            f"Department '{dept.department_code}' exists with different data "
                            "(update_strategy=preserve_existing)."
                        ),
                    )
                )
            else:
                d_updated += 1

        c_created = c_updated = c_unchanged = 0
        for cat in batch.categories:
            cur_c = existing_cats.get((cat.category_code, cat.subcategory_code or ""))
            if cur_c is None:
                c_created += 1
            elif categories_equal(cur_c, cat):
                c_unchanged += 1
            elif update_strategy == "preserve_existing":
                errors.append(
                    CsvValidationErrorItem(
                        dataset="categories",
                        row_number=0,
                        field="category_code",
                        message=(
                            f"Category '{cat.category_code}' exists with different data "
                            "(update_strategy=preserve_existing)."
                        ),
                    )
                )
            else:
                c_updated += 1

        m_created = m_updated = m_unchanged = 0
        simulated_maps: dict[tuple[UUID, UUID], CategoryDepartmentMappingRecord] = dict(
            existing_maps
        )
        for m_rec in batch.mappings:
            cur_m = existing_maps.get((m_rec.category_id, m_rec.department_id))
            if cur_m is None:
                m_created += 1
                simulated_maps[(m_rec.category_id, m_rec.department_id)] = m_rec
            elif (
                cur_m.is_primary == m_rec.is_primary
                and cur_m.priority == m_rec.priority
                and cur_m.default_assignee == m_rec.default_assignee
                and cur_m.is_active == m_rec.is_active
            ):
                m_unchanged += 1
            elif update_strategy == "preserve_existing":
                errors.append(
                    CsvValidationErrorItem(
                        dataset="mappings",
                        row_number=0,
                        field="department_code",
                        message=(
                            f"Mapping '{m_rec.category_code}' -> '{m_rec.department_code}' "
                            "exists with different attributes "
                            "(update_strategy=preserve_existing)."
                        ),
                    )
                )
            else:
                m_updated += 1
                simulated_maps[(m_rec.category_id, m_rec.department_id)] = m_rec

        primary_counts: dict[UUID, int] = {}
        primary_names: dict[UUID, str] = {}
        for m_item in simulated_maps.values():
            if m_item.is_active and m_item.is_primary:
                primary_counts[m_item.category_id] = primary_counts.get(m_item.category_id, 0) + 1
                primary_names[m_item.category_id] = m_item.category_code
        for cid, count in primary_counts.items():
            if count > 1:
                errors.append(
                    CsvValidationErrorItem(
                        dataset="mappings",
                        row_number=0,
                        field="is_primary",
                        message=(
                            f"Category '{primary_names[cid]}' would have {count} active primary "
                            "mappings after import."
                        ),
                    )
                )

        return MasterDataImportSummary(
            valid=len(errors) == 0,
            dry_run=True,
            applied=False,
            source_version=source_version,
            update_strategy=update_strategy,
            departments_parsed=batch.departments_parsed,
            categories_parsed=batch.categories_parsed,
            mappings_parsed=batch.mappings_parsed,
            departments_created=d_created,
            departments_updated=d_updated,
            departments_unchanged=d_unchanged,
            categories_created=c_created,
            categories_updated=c_updated,
            categories_unchanged=c_unchanged,
            mappings_created=m_created,
            mappings_updated=m_updated,
            mappings_unchanged=m_unchanged,
            errors=errors,
        )
