"""PostgreSQL persistence repository for institutional categories, departments, and mappings."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, asc, desc, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.core.errors import ConflictError, ServiceUnavailableError, ValidationAppError
from app.core.logging import APP_LOGGER_NAME
from app.database.engine import DatabaseManager
from app.database.tables import (
    categories_table,
    category_department_mappings_table,
    departments_table,
    grievance_categories_table,
)
from app.interfaces.master_data import MasterDataApplyResult, UpdateStrategy
from app.models.master_data import (
    CategoryDepartmentMappingRecord,
    DepartmentRecord,
    GrievanceCategoryRecord,
    categories_equal,
    departments_equal,
    mappings_equal,
    normalize_master_code,
)

_repo_logger = logging.getLogger(f"{APP_LOGGER_NAME}.master_data_repository")


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _row_to_grievance_category(row: RowMapping) -> GrievanceCategoryRecord:
    return GrievanceCategoryRecord(
        id=row["id"],
        category_code=str(row["category_code"]),
        category_name=str(row["category_name"]),
        subcategory_code=(
            str(row["subcategory_code"]) if row["subcategory_code"] is not None else None
        ),
        subcategory_name=(
            str(row["subcategory_name"]) if row["subcategory_name"] is not None else None
        ),
        description=str(row["description"] or ""),
        is_sensitive=bool(row["is_sensitive"]),
        requires_identity_hiding=bool(row["requires_identity_hiding"]),
        requires_human_review=bool(row["requires_human_review"]),
        auto_resolution_allowed=bool(row["auto_resolution_allowed"]),
        default_sla_days=int(row["default_sla_days"]),
        is_active=bool(row["is_active"]),
        source_version=str(row["source_version"]),
        created_at=_to_utc(row["created_at"]),
        updated_at=_to_utc(row["updated_at"]),
    )


def _row_to_department(row: RowMapping) -> DepartmentRecord:
    raw_contact: Any = row["contact_channel_metadata"]
    return DepartmentRecord(
        id=row["id"],
        department_code=str(row["department_code"]),
        department_name=str(row["department_name"]),
        description=str(row["description"] or ""),
        jurisdiction=str(row["jurisdiction"]),
        taluka=str(row["taluka"]) if row["taluka"] is not None else None,
        is_active=bool(row["is_active"]),
        contact_channel_metadata=dict(raw_contact) if isinstance(raw_contact, dict) else {},
        mock_webhook_endpoint=(
            str(row["mock_webhook_endpoint"]) if row["mock_webhook_endpoint"] is not None else None
        ),
        source_version=str(row["source_version"]),
        created_at=_to_utc(row["created_at"]),
        updated_at=_to_utc(row["updated_at"]),
    )


def _row_to_mapping_pair(
    row: RowMapping,
) -> tuple[CategoryDepartmentMappingRecord, DepartmentRecord]:
    dept = _row_to_department(row)
    mapping = CategoryDepartmentMappingRecord(
        id=row["mapping_id"],
        category_id=row["category_id"],
        department_id=row["department_id"],
        category_code=str(row["cat_code"]),
        subcategory_code=(str(row["sub_code"]) if row["sub_code"] is not None else None),
        department_code=dept.department_code,
        default_assignee=(
            str(row["default_assignee"]) if row["default_assignee"] is not None else None
        ),
        priority=int(row["priority"]),
        is_primary=bool(row["map_is_primary"]),
        is_active=bool(row["map_is_active"]),
        source_version=str(row["map_source_version"]),
        created_at=_to_utc(row["map_created_at"]),
        updated_at=_to_utc(row["map_updated_at"]),
    )
    return mapping, dept


class PostgreSQLMasterDataRepository:
    """Durable PostgreSQL MasterDataRepository with transactional CSV batch ingestion."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager

    async def has_authoritative_categories(self) -> bool:
        """Return True when at least one row exists in grievance_categories."""
        stmt = select(grievance_categories_table.c.id).limit(1)
        try:
            async with self._db.session_scope() as (session, _):
                return (await session.execute(stmt)).first() is not None
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed checking grievance_categories availability",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def list_grievance_categories(
        self,
        *,
        active_only: bool = True,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[GrievanceCategoryRecord, ...]:
        """List institutional categories ordered deterministically."""
        if limit < 1 or offset < 0:
            raise ValidationAppError("Pagination bounds must satisfy limit >= 1 and offset >= 0.")
        stmt = select(grievance_categories_table)
        if active_only:
            stmt = stmt.where(grievance_categories_table.c.is_active.is_(True))
        stmt = (
            stmt.order_by(
                asc(grievance_categories_table.c.category_code),
                asc(func.coalesce(grievance_categories_table.c.subcategory_code, "")),
            )
            .limit(limit)
            .offset(offset)
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_grievance_category(row) for row in rows)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed listing grievance_categories",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def list_by_category_code(
        self,
        category_code: str,
        *,
        active_only: bool = True,
    ) -> tuple[GrievanceCategoryRecord, ...]:
        """Return matching rows for category_code sorted deterministically."""
        normalized = normalize_master_code(category_code, field_name="category_code")
        stmt = select(grievance_categories_table).where(
            grievance_categories_table.c.category_code == normalized
        )
        if active_only:
            stmt = stmt.where(grievance_categories_table.c.is_active.is_(True))
        stmt = stmt.order_by(
            asc(grievance_categories_table.c.subcategory_code.isnot(None)),
            asc(func.coalesce(grievance_categories_table.c.subcategory_code, "")),
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_grievance_category(row) for row in rows)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed querying grievance_categories by code",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def get_grievance_category(
        self,
        category_code: str,
        *,
        subcategory_code: str | None = None,
        active_only: bool = True,
    ) -> GrievanceCategoryRecord | None:
        """Resolve an institutional category row cleanly."""
        norm_cat = normalize_master_code(category_code, field_name="category_code")
        norm_sub = (
            normalize_master_code(subcategory_code, field_name="subcategory_code")
            if subcategory_code and subcategory_code.strip()
            else None
        )
        rows = await self.list_by_category_code(norm_cat, active_only=active_only)
        if norm_sub is not None:
            for item in rows:
                if item.subcategory_code == norm_sub:
                    return item
            return None
        for item in rows:
            if item.subcategory_code is None:
                return item
        return rows[0] if len(rows) == 1 else None

    async def list_departments(
        self,
        *,
        jurisdiction: str | None = None,
        taluka: str | None = None,
        active_only: bool = True,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[DepartmentRecord, ...]:
        """List departments filtered optionally by jurisdiction and taluka."""
        if limit < 1 or offset < 0:
            raise ValidationAppError("Pagination bounds must satisfy limit >= 1 and offset >= 0.")
        stmt = select(departments_table)
        if active_only:
            stmt = stmt.where(departments_table.c.is_active.is_(True))
        if jurisdiction and jurisdiction.strip():
            stmt = stmt.where(
                func.lower(departments_table.c.jurisdiction) == jurisdiction.strip().lower()
            )
        if taluka and taluka.strip():
            stmt = stmt.where(
                (departments_table.c.taluka.is_(None))
                | (func.lower(departments_table.c.taluka) == taluka.strip().lower())
            )
        stmt = stmt.order_by(asc(departments_table.c.department_code)).limit(limit).offset(offset)
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_department(row) for row in rows)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed listing departments",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def get_department(
        self,
        department_code: str,
        *,
        active_only: bool = False,
    ) -> DepartmentRecord | None:
        """Fetch a single department by normalized code."""
        normalized = normalize_master_code(department_code, field_name="department_code")
        stmt = select(departments_table).where(departments_table.c.department_code == normalized)
        if active_only:
            stmt = stmt.where(departments_table.c.is_active.is_(True))
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                return _row_to_department(row) if row is not None else None
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed loading department by code",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def list_mappings_for_category(
        self,
        category_id: UUID,
        *,
        active_only: bool = True,
    ) -> tuple[tuple[CategoryDepartmentMappingRecord, DepartmentRecord], ...]:
        """List deterministic (mapping, department) pairs sorted by primary/priority/code."""
        m = category_department_mappings_table
        d = departments_table
        c = grievance_categories_table
        stmt = (
            select(
                d,
                m.c.id.label("mapping_id"),
                m.c.category_id.label("category_id"),
                m.c.department_id.label("department_id"),
                c.c.category_code.label("cat_code"),
                c.c.subcategory_code.label("sub_code"),
                m.c.default_assignee.label("default_assignee"),
                m.c.priority.label("priority"),
                m.c.is_primary.label("map_is_primary"),
                m.c.is_active.label("map_is_active"),
                m.c.source_version.label("map_source_version"),
                m.c.created_at.label("map_created_at"),
                m.c.updated_at.label("map_updated_at"),
            )
            .select_from(m.join(d, m.c.department_id == d.c.id).join(c, m.c.category_id == c.c.id))
            .where(m.c.category_id == category_id)
        )
        if active_only:
            stmt = stmt.where(and_(m.c.is_active.is_(True), d.c.is_active.is_(True)))
        stmt = stmt.order_by(desc(m.c.is_primary), asc(m.c.priority), asc(d.c.department_code))
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_mapping_pair(row) for row in rows)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed loading category-department mappings",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def apply_import_batch(
        self,
        *,
        departments: Sequence[DepartmentRecord],
        categories: Sequence[GrievanceCategoryRecord],
        mappings: Sequence[CategoryDepartmentMappingRecord],
        update_strategy: UpdateStrategy,
        now: datetime,
    ) -> MasterDataApplyResult:
        """Persist departments, categories, and mappings in a single transaction."""
        try:
            async with self._db.transaction(), self._db.session_scope() as (session, _):
                dept_created = dept_updated = dept_unchanged = 0
                dept_id_by_code: dict[str, UUID] = {}

                if departments:
                    existing_dept_rows = (
                        (
                            await session.execute(
                                select(departments_table).where(
                                    departments_table.c.department_code.in_(
                                        [d.department_code for d in departments]
                                    )
                                )
                            )
                        )
                        .mappings()
                        .all()
                    )
                    existing_depts = {
                        str(r["department_code"]): _row_to_department(r) for r in existing_dept_rows
                    }
                    for dept in departments:
                        current = existing_depts.get(dept.department_code)
                        if current is None:
                            await session.execute(
                                departments_table.insert().values(
                                    id=dept.id,
                                    department_code=dept.department_code,
                                    department_name=dept.department_name,
                                    description=dept.description,
                                    jurisdiction=dept.jurisdiction,
                                    taluka=dept.taluka,
                                    is_active=dept.is_active,
                                    contact_channel_metadata=dept.contact_channel_metadata,
                                    mock_webhook_endpoint=dept.mock_webhook_endpoint,
                                    source_version=dept.source_version,
                                    created_at=dept.created_at,
                                    updated_at=dept.updated_at,
                                )
                            )
                            dept_id_by_code[dept.department_code] = dept.id
                            dept_created += 1
                        elif departments_equal(current, dept):
                            dept_id_by_code[dept.department_code] = current.id
                            dept_unchanged += 1
                        elif update_strategy == "preserve_existing":
                            raise ConflictError(
                                f"Department '{dept.department_code}' already exists with "
                                "different data.",
                                code="master_data_conflict",
                            )
                        else:
                            await session.execute(
                                update(departments_table)
                                .where(departments_table.c.id == current.id)
                                .values(
                                    department_name=dept.department_name,
                                    description=dept.description,
                                    jurisdiction=dept.jurisdiction,
                                    taluka=dept.taluka,
                                    is_active=dept.is_active,
                                    contact_channel_metadata=dept.contact_channel_metadata,
                                    mock_webhook_endpoint=dept.mock_webhook_endpoint,
                                    source_version=dept.source_version,
                                    updated_at=now,
                                )
                            )
                            dept_id_by_code[dept.department_code] = current.id
                            dept_updated += 1

                # Load any previously imported departments needed by mappings.
                needed_dept_codes = {
                    m.department_code for m in mappings if m.department_code not in dept_id_by_code
                }
                if needed_dept_codes:
                    extra_rows = (
                        (
                            await session.execute(
                                select(
                                    departments_table.c.id,
                                    departments_table.c.department_code,
                                ).where(departments_table.c.department_code.in_(needed_dept_codes))
                            )
                        )
                        .mappings()
                        .all()
                    )
                    for r in extra_rows:
                        dept_id_by_code[str(r["department_code"])] = r["id"]

                for code in needed_dept_codes:
                    if code not in dept_id_by_code:
                        raise ValidationAppError(
                            f"Referenced department_code '{code}' does not exist.",
                            code="missing_department_reference",
                        )

                cat_created = cat_updated = cat_unchanged = 0
                cat_id_remap: dict[UUID, UUID] = {}

                if categories:
                    existing_cat_rows = (
                        (
                            await session.execute(
                                select(grievance_categories_table).where(
                                    grievance_categories_table.c.category_code.in_(
                                        [c.category_code for c in categories]
                                    )
                                )
                            )
                        )
                        .mappings()
                        .all()
                    )
                    existing_cats = {
                        (str(r["category_code"]), str(r["subcategory_code"] or "")): (
                            _row_to_grievance_category(r)
                        )
                        for r in existing_cat_rows
                    }
                    # Track parent categories to keep legacy `categories` FK table synced.
                    parent_labels: dict[str, str] = {}
                    for cat in categories:
                        parent_labels[cat.category_code] = cat.category_name
                        key = (cat.category_code, cat.subcategory_code or "")
                        current_cat = existing_cats.get(key)
                        if current_cat is None:
                            await session.execute(
                                grievance_categories_table.insert().values(
                                    id=cat.id,
                                    category_code=cat.category_code,
                                    category_name=cat.category_name,
                                    subcategory_code=cat.subcategory_code,
                                    subcategory_name=cat.subcategory_name,
                                    description=cat.description,
                                    is_sensitive=cat.is_sensitive,
                                    requires_identity_hiding=cat.requires_identity_hiding,
                                    requires_human_review=cat.requires_human_review,
                                    auto_resolution_allowed=cat.auto_resolution_allowed,
                                    default_sla_days=cat.default_sla_days,
                                    is_active=cat.is_active,
                                    source_version=cat.source_version,
                                    created_at=cat.created_at,
                                    updated_at=cat.updated_at,
                                )
                            )
                            cat_id_remap[cat.id] = cat.id
                            cat_created += 1
                        elif categories_equal(current_cat, cat):
                            cat_id_remap[cat.id] = current_cat.id
                            cat_unchanged += 1
                        elif update_strategy == "preserve_existing":
                            raise ConflictError(
                                f"Category '{cat.category_code}' already exists with "
                                "different data.",
                                code="master_data_conflict",
                            )
                        else:
                            await session.execute(
                                update(grievance_categories_table)
                                .where(grievance_categories_table.c.id == current_cat.id)
                                .values(
                                    category_name=cat.category_name,
                                    subcategory_name=cat.subcategory_name,
                                    description=cat.description,
                                    is_sensitive=cat.is_sensitive,
                                    requires_identity_hiding=cat.requires_identity_hiding,
                                    requires_human_review=cat.requires_human_review,
                                    auto_resolution_allowed=cat.auto_resolution_allowed,
                                    default_sla_days=cat.default_sla_days,
                                    is_active=cat.is_active,
                                    source_version=cat.source_version,
                                    updated_at=now,
                                )
                            )
                            cat_id_remap[cat.id] = current_cat.id
                            cat_updated += 1

                    # Keep legacy `categories` table compatible for complaints FK constraints.
                    for sort_offset, (code, name) in enumerate(parent_labels.items()):
                        compat_stmt = pg_insert(categories_table).values(
                            code=code,
                            label_en=name[:120],
                            label_hi=name[:120],
                            label_mr=name[:120],
                            is_active=True,
                            sort_order=100 + sort_offset,
                            created_at=now,
                            updated_at=now,
                        )
                        if update_strategy == "overwrite":
                            compat_stmt = compat_stmt.on_conflict_do_update(
                                index_elements=[categories_table.c.code],
                                set_={
                                    "label_en": compat_stmt.excluded.label_en,
                                    "label_hi": compat_stmt.excluded.label_hi,
                                    "label_mr": compat_stmt.excluded.label_mr,
                                    "updated_at": now,
                                },
                            )
                        else:
                            compat_stmt = compat_stmt.on_conflict_do_nothing(
                                index_elements=[categories_table.c.code]
                            )
                        await session.execute(compat_stmt)

                map_created = map_updated = map_unchanged = 0
                if mappings:
                    resolved_maps: list[CategoryDepartmentMappingRecord] = []
                    for m_rec in mappings:
                        real_cat_id = cat_id_remap.get(m_rec.category_id, m_rec.category_id)
                        real_dept_id = dept_id_by_code.get(m_rec.department_code)
                        if real_dept_id is None:
                            raise ValidationAppError(
                                f"Unknown department_code '{m_rec.department_code}'.",
                                code="missing_department_reference",
                            )
                        resolved_maps.append(
                            m_rec.model_copy(
                                update={"category_id": real_cat_id, "department_id": real_dept_id}
                            )
                        )

                    touched_cat_ids = {m_rec.category_id for m_rec in resolved_maps}
                    existing_map_rows = (
                        (
                            await session.execute(
                                select(category_department_mappings_table).where(
                                    category_department_mappings_table.c.category_id.in_(
                                        touched_cat_ids
                                    )
                                )
                            )
                        )
                        .mappings()
                        .all()
                    )
                    existing_maps = {
                        (r["category_id"], r["department_id"]): r for r in existing_map_rows
                    }

                    # If overwrite is swapping primary department, demote old primary first.
                    if update_strategy == "overwrite":
                        promoting_cats = {
                            m_rec.category_id
                            for m_rec in resolved_maps
                            if m_rec.is_primary and m_rec.is_active
                        }
                        if promoting_cats:
                            await session.execute(
                                update(category_department_mappings_table)
                                .where(
                                    and_(
                                        category_department_mappings_table.c.category_id.in_(
                                            promoting_cats
                                        ),
                                        category_department_mappings_table.c.is_active.is_(True),
                                        category_department_mappings_table.c.is_primary.is_(True),
                                    )
                                )
                                .values(is_primary=False, updated_at=now)
                            )
                            # Refresh snapshot of updated existing flags
                            existing_map_rows = (
                                (
                                    await session.execute(
                                        select(category_department_mappings_table).where(
                                            category_department_mappings_table.c.category_id.in_(
                                                touched_cat_ids
                                            )
                                        )
                                    )
                                )
                                .mappings()
                                .all()
                            )
                            existing_maps = {
                                (r["category_id"], r["department_id"]): r for r in existing_map_rows
                            }

                    for m_rec in resolved_maps:
                        existing_row = existing_maps.get((m_rec.category_id, m_rec.department_id))
                        if existing_row is None:
                            await session.execute(
                                category_department_mappings_table.insert().values(
                                    id=m_rec.id,
                                    category_id=m_rec.category_id,
                                    department_id=m_rec.department_id,
                                    default_assignee=m_rec.default_assignee,
                                    priority=m_rec.priority,
                                    is_primary=m_rec.is_primary,
                                    is_active=m_rec.is_active,
                                    source_version=m_rec.source_version,
                                    created_at=m_rec.created_at,
                                    updated_at=m_rec.updated_at,
                                )
                            )
                            map_created += 1
                            continue

                        current_map = CategoryDepartmentMappingRecord(
                            id=existing_row["id"],
                            category_id=existing_row["category_id"],
                            department_id=existing_row["department_id"],
                            category_code=m_rec.category_code,
                            subcategory_code=m_rec.subcategory_code,
                            department_code=m_rec.department_code,
                            default_assignee=existing_row["default_assignee"],
                            priority=int(existing_row["priority"]),
                            is_primary=bool(existing_row["is_primary"]),
                            is_active=bool(existing_row["is_active"]),
                            source_version=str(existing_row["source_version"]),
                            created_at=_to_utc(existing_row["created_at"]),
                            updated_at=_to_utc(existing_row["updated_at"]),
                        )
                        if mappings_equal(current_map, m_rec):
                            map_unchanged += 1
                        elif update_strategy == "preserve_existing":
                            raise ConflictError(
                                f"Mapping for '{m_rec.category_code}' -> "
                                f"'{m_rec.department_code}' already exists with different data.",
                                code="master_data_conflict",
                            )
                        else:
                            await session.execute(
                                update(category_department_mappings_table)
                                .where(
                                    category_department_mappings_table.c.id == existing_row["id"]
                                )
                                .values(
                                    default_assignee=m_rec.default_assignee,
                                    priority=m_rec.priority,
                                    is_primary=m_rec.is_primary,
                                    is_active=m_rec.is_active,
                                    source_version=m_rec.source_version,
                                    updated_at=now,
                                )
                            )
                            map_updated += 1

                return MasterDataApplyResult(
                    departments_created=dept_created,
                    departments_updated=dept_updated,
                    departments_unchanged=dept_unchanged,
                    categories_created=cat_created,
                    categories_updated=cat_updated,
                    categories_unchanged=cat_unchanged,
                    mappings_created=map_created,
                    mappings_updated=map_updated,
                    mappings_unchanged=map_unchanged,
                )
        except (ConflictError, ValidationAppError, ServiceUnavailableError):
            raise
        except IntegrityError as exc:
            _repo_logger.warning(
                "Master-data batch rejected due to DB integrity constraint",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ConflictError(
                "Master-data import violated uniqueness or primary-mapping constraints.",
                code="master_data_integrity_conflict",
            ) from exc
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed persisting master-data batch to PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc
