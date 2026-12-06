"""Persistence protocols for institutional master data and CSV import batches."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from app.models.master_data import (
    CategoryDepartmentMappingRecord,
    DepartmentRecord,
    GrievanceCategoryRecord,
)

UpdateStrategy = Literal["preserve_existing", "overwrite"]


@dataclass(frozen=True, slots=True)
class MasterDataApplyResult:
    """Summary counts from an atomic master-data import persistence batch."""

    departments_created: int
    departments_updated: int
    departments_unchanged: int
    categories_created: int
    categories_updated: int
    categories_unchanged: int
    mappings_created: int
    mappings_updated: int
    mappings_unchanged: int


class MasterDataRepository(Protocol):
    """Protocol abstracting durable storage for institutional categories and departments."""

    async def has_authoritative_categories(self) -> bool:
        """Return True if any institutional categories have been imported."""
        ...

    async def list_grievance_categories(
        self,
        *,
        active_only: bool = True,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[GrievanceCategoryRecord, ...]:
        """List authoritative institutional categories with pagination."""
        ...

    async def list_by_category_code(
        self,
        category_code: str,
        *,
        active_only: bool = True,
    ) -> tuple[GrievanceCategoryRecord, ...]:
        """Return matching rows for a category code (including any subcategories)."""
        ...

    async def get_grievance_category(
        self,
        category_code: str,
        *,
        subcategory_code: str | None = None,
        active_only: bool = True,
    ) -> GrievanceCategoryRecord | None:
        """Resolve an institutional category by normalized code and optional subcategory."""
        ...

    async def list_departments(
        self,
        *,
        jurisdiction: str | None = None,
        taluka: str | None = None,
        active_only: bool = True,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[DepartmentRecord, ...]:
        """List departments filtered optionally by jurisdiction/taluka with pagination."""
        ...

    async def get_department(
        self,
        department_code: str,
        *,
        active_only: bool = False,
    ) -> DepartmentRecord | None:
        """Fetch a single department by normalized code."""
        ...

    async def list_mappings_for_category(
        self,
        category_id: UUID,
        *,
        active_only: bool = True,
    ) -> tuple[tuple[CategoryDepartmentMappingRecord, DepartmentRecord], ...]:
        """List joined (mapping, department) pairs sorted deterministically."""
        ...

    async def apply_import_batch(
        self,
        *,
        departments: Sequence[DepartmentRecord],
        categories: Sequence[GrievanceCategoryRecord],
        mappings: Sequence[CategoryDepartmentMappingRecord],
        update_strategy: UpdateStrategy,
        now: datetime,
    ) -> MasterDataApplyResult:
        """Atomically persist validated departments, categories, and mappings."""
        ...
