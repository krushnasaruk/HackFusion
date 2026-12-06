"""In-memory MasterDataRepository for isolated unit tests and memory mode."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from app.core.errors import ConflictError, ValidationAppError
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


class InMemoryMasterDataRepository:
    """Concurrency-safe in-memory master-data repository mirroring PostgreSQL invariants."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._categories: dict[tuple[str, str], GrievanceCategoryRecord] = {}
        self._categories_by_id: dict[UUID, GrievanceCategoryRecord] = {}
        self._departments: dict[str, DepartmentRecord] = {}
        self._departments_by_id: dict[UUID, DepartmentRecord] = {}
        self._mappings: dict[tuple[UUID, UUID], CategoryDepartmentMappingRecord] = {}

    async def has_authoritative_categories(self) -> bool:
        """Return True if any institutional categories have been imported."""
        async with self._lock:
            return bool(self._categories)

    async def list_grievance_categories(
        self,
        *,
        active_only: bool = True,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[GrievanceCategoryRecord, ...]:
        """List authoritative institutional categories sorted deterministically."""
        if limit < 1 or offset < 0:
            raise ValidationAppError("Pagination bounds must satisfy limit >= 1 and offset >= 0.")
        async with self._lock:
            rows = [
                cat for cat in self._categories.values() if (cat.is_active if active_only else True)
            ]
            rows.sort(key=lambda item: (item.category_code, item.subcategory_code or ""))
            return tuple(rows[offset : offset + limit])

    async def list_by_category_code(
        self,
        category_code: str,
        *,
        active_only: bool = True,
    ) -> tuple[GrievanceCategoryRecord, ...]:
        """Return all rows sharing category_code (including subcategories)."""
        normalized = normalize_master_code(category_code, field_name="category_code")
        async with self._lock:
            rows = [
                cat
                for cat in self._categories.values()
                if cat.category_code == normalized and (cat.is_active if active_only else True)
            ]
            rows.sort(
                key=lambda item: (item.subcategory_code is not None, item.subcategory_code or "")
            )
            return tuple(rows)

    async def get_grievance_category(
        self,
        category_code: str,
        *,
        subcategory_code: str | None = None,
        active_only: bool = True,
    ) -> GrievanceCategoryRecord | None:
        """Resolve a category row by category_code and optional subcategory_code."""
        norm_cat = normalize_master_code(category_code, field_name="category_code")
        norm_sub = (
            normalize_master_code(subcategory_code, field_name="subcategory_code")
            if subcategory_code and subcategory_code.strip()
            else None
        )
        async with self._lock:
            if norm_sub is not None:
                found = self._categories.get((norm_cat, norm_sub))
                if found is not None and (found.is_active or not active_only):
                    return found
                return None

            exact = self._categories.get((norm_cat, ""))
            if exact is not None and (exact.is_active or not active_only):
                return exact

            matches = [
                cat
                for (code, _), cat in sorted(self._categories.items())
                if code == norm_cat and (cat.is_active or not active_only)
            ]
            return matches[0] if len(matches) == 1 else None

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
        jur_norm = jurisdiction.strip().lower() if jurisdiction and jurisdiction.strip() else None
        tal_norm = taluka.strip().lower() if taluka and taluka.strip() else None
        async with self._lock:
            filtered: list[DepartmentRecord] = []
            for dept in self._departments.values():
                if active_only and not dept.is_active:
                    continue
                if jur_norm is not None and dept.jurisdiction.lower() != jur_norm:
                    continue
                if (
                    tal_norm is not None
                    and dept.taluka is not None
                    and dept.taluka.lower() != tal_norm
                ):
                    continue
                filtered.append(dept)
            filtered.sort(key=lambda item: item.department_code)
            return tuple(filtered[offset : offset + limit])

    async def get_department(
        self,
        department_code: str,
        *,
        active_only: bool = False,
    ) -> DepartmentRecord | None:
        """Fetch a department by normalized department_code."""
        normalized = normalize_master_code(department_code, field_name="department_code")
        async with self._lock:
            found = self._departments.get(normalized)
            if found is None:
                return None
            if active_only and not found.is_active:
                return None
            return found

    async def list_mappings_for_category(
        self,
        category_id: UUID,
        *,
        active_only: bool = True,
    ) -> tuple[tuple[CategoryDepartmentMappingRecord, DepartmentRecord], ...]:
        """Return joined (mapping, department) rows sorted deterministically."""
        async with self._lock:
            pairs: list[tuple[CategoryDepartmentMappingRecord, DepartmentRecord]] = []
            for (cat_id, dept_id), mapping in self._mappings.items():
                if cat_id != category_id:
                    continue
                if active_only and not mapping.is_active:
                    continue
                dept = self._departments_by_id.get(dept_id)
                if dept is None or (active_only and not dept.is_active):
                    continue
                pairs.append((mapping, dept))
            pairs.sort(
                key=lambda pair: (
                    not pair[0].is_primary,
                    pair[0].priority,
                    pair[1].department_code,
                )
            )
            return tuple(pairs)

    async def apply_import_batch(
        self,
        *,
        departments: Sequence[DepartmentRecord],
        categories: Sequence[GrievanceCategoryRecord],
        mappings: Sequence[CategoryDepartmentMappingRecord],
        update_strategy: UpdateStrategy,
        now: datetime,
    ) -> MasterDataApplyResult:
        """Validate and apply master-data batch atomically (all-or-nothing)."""
        async with self._lock:
            next_depts = dict(self._departments)
            next_depts_id = dict(self._departments_by_id)
            next_cats = dict(self._categories)
            next_cats_id = dict(self._categories_by_id)
            next_maps = dict(self._mappings)

            dept_created = dept_updated = dept_unchanged = 0
            dept_id_remap: dict[UUID, UUID] = {}

            for dept in departments:
                existing_dept = next_depts.get(dept.department_code)
                if existing_dept is None:
                    next_depts[dept.department_code] = dept
                    next_depts_id[dept.id] = dept
                    dept_id_remap[dept.id] = dept.id
                    dept_created += 1
                elif departments_equal(existing_dept, dept):
                    dept_id_remap[dept.id] = existing_dept.id
                    dept_unchanged += 1
                elif update_strategy == "preserve_existing":
                    raise ConflictError(
                        f"Department '{dept.department_code}' already exists with different data.",
                        code="master_data_conflict",
                    )
                else:
                    updated_dept = dept.model_copy(
                        update={
                            "id": existing_dept.id,
                            "created_at": existing_dept.created_at,
                            "updated_at": now,
                        }
                    )
                    next_depts[dept.department_code] = updated_dept
                    next_depts_id[existing_dept.id] = updated_dept
                    dept_id_remap[dept.id] = existing_dept.id
                    dept_updated += 1

            cat_created = cat_updated = cat_unchanged = 0
            cat_id_remap: dict[UUID, UUID] = {}

            for cat in categories:
                key = (cat.category_code, cat.subcategory_code or "")
                existing_cat = next_cats.get(key)
                if existing_cat is None:
                    next_cats[key] = cat
                    next_cats_id[cat.id] = cat
                    cat_id_remap[cat.id] = cat.id
                    cat_created += 1
                elif categories_equal(existing_cat, cat):
                    cat_id_remap[cat.id] = existing_cat.id
                    cat_unchanged += 1
                elif update_strategy == "preserve_existing":
                    raise ConflictError(
                        f"Category '{cat.category_code}' already exists with different data.",
                        code="master_data_conflict",
                    )
                else:
                    updated_cat = cat.model_copy(
                        update={
                            "id": existing_cat.id,
                            "created_at": existing_cat.created_at,
                            "updated_at": now,
                        }
                    )
                    next_cats[key] = updated_cat
                    next_cats_id[existing_cat.id] = updated_cat
                    cat_id_remap[cat.id] = existing_cat.id
                    cat_updated += 1

            map_created = map_updated = map_unchanged = 0
            for mapping in mappings:
                resolved_cat_id = cat_id_remap.get(mapping.category_id, mapping.category_id)
                resolved_dept_id = dept_id_remap.get(mapping.department_id)
                if resolved_dept_id is None:
                    existing_dept = next_depts.get(mapping.department_code)
                    if existing_dept is None:
                        raise ValidationAppError(
                            f"Unknown department_code '{mapping.department_code}'.",
                            code="missing_department_reference",
                        )
                    resolved_dept_id = existing_dept.id

                map_key = (resolved_cat_id, resolved_dept_id)
                normalized_map = mapping.model_copy(
                    update={"category_id": resolved_cat_id, "department_id": resolved_dept_id}
                )
                existing_map = next_maps.get(map_key)
                if existing_map is None:
                    if normalized_map.is_primary and normalized_map.is_active:
                        for key_pair, candidate in list(next_maps.items()):
                            if (
                                key_pair[0] == resolved_cat_id
                                and candidate.is_primary
                                and candidate.is_active
                            ):
                                if update_strategy == "preserve_existing":
                                    raise ConflictError(
                                        "Category already has an active primary mapping.",
                                        code="master_data_conflict",
                                    )
                                next_maps[key_pair] = candidate.model_copy(
                                    update={"is_primary": False, "updated_at": now}
                                )
                    next_maps[map_key] = normalized_map
                    map_created += 1
                elif mappings_equal(existing_map, normalized_map):
                    map_unchanged += 1
                elif update_strategy == "preserve_existing":
                    raise ConflictError(
                        "Category-department mapping already exists with different attributes.",
                        code="master_data_conflict",
                    )
                else:
                    if normalized_map.is_primary and normalized_map.is_active:
                        for key_pair, candidate in list(next_maps.items()):
                            if (
                                key_pair[0] == resolved_cat_id
                                and key_pair != map_key
                                and candidate.is_primary
                                and candidate.is_active
                            ):
                                next_maps[key_pair] = candidate.model_copy(
                                    update={"is_primary": False, "updated_at": now}
                                )
                    next_maps[map_key] = normalized_map.model_copy(
                        update={
                            "id": existing_map.id,
                            "created_at": existing_map.created_at,
                            "updated_at": now,
                        }
                    )
                    map_updated += 1

            # Commit in-memory maps atomically only after entire batch succeeds.
            self._departments = next_depts
            self._departments_by_id = next_depts_id
            self._categories = next_cats
            self._categories_by_id = next_cats_id
            self._mappings = next_maps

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
