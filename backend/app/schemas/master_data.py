"""Request and response schemas for institutional master data and CSV imports."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.category_labels import category_labels
from app.models.enums import Language
from app.models.master_data import (
    CategoryDepartmentMappingRecord,
    DepartmentRecord,
    GrievanceCategoryRecord,
)


class CategoryItemResponse(BaseModel):
    """Sanitized category representation for `/api/v1/categories`."""

    category_code: str
    category_name: str
    labels: dict[Language, str]
    subcategory_code: str | None = None
    subcategory_name: str | None = None
    description: str = ""
    is_sensitive: bool | None = None
    requires_identity_hiding: bool | None = None
    requires_human_review: bool
    auto_resolution_allowed: bool
    default_sla_days: int | None = None
    is_active: bool = True
    is_temporary: bool = False
    source_version: str

    @classmethod
    def from_master_record(cls, record: GrievanceCategoryRecord) -> CategoryItemResponse:
        """Convert an authoritative GrievanceCategoryRecord into an API DTO."""
        return cls(
            category_code=record.category_code,
            category_name=record.category_name,
            labels=category_labels(record.category_name),
            subcategory_code=record.subcategory_code,
            subcategory_name=record.subcategory_name,
            description=record.description,
            is_sensitive=record.is_sensitive,
            requires_identity_hiding=record.requires_identity_hiding,
            requires_human_review=record.requires_human_review,
            auto_resolution_allowed=record.auto_resolution_allowed,
            default_sla_days=record.default_sla_days,
            is_active=record.is_active,
            is_temporary=False,
            source_version=record.source_version,
        )


class CategoryListResponse(BaseModel):
    """Paginated category directory response."""

    items: list[CategoryItemResponse]
    limit: int
    offset: int
    has_more: bool


class DepartmentItemResponse(BaseModel):
    """Department directory response DTO."""

    department_code: str
    department_name: str
    description: str
    jurisdiction: str
    taluka: str | None = None
    is_active: bool
    contact_channel_metadata: dict[str, Any]
    mock_webhook_endpoint: str | None = None
    source_version: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_record(cls, record: DepartmentRecord) -> DepartmentItemResponse:
        """Convert DepartmentRecord into an API DTO."""
        return cls(
            department_code=record.department_code,
            department_name=record.department_name,
            description=record.description,
            jurisdiction=record.jurisdiction,
            taluka=record.taluka,
            is_active=record.is_active,
            contact_channel_metadata=dict(record.contact_channel_metadata),
            mock_webhook_endpoint=record.mock_webhook_endpoint,
            source_version=record.source_version,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )


class CategoryMappingSummary(BaseModel):
    """Deterministic mapping view returned on detailed category lookup."""

    department_code: str
    department_name: str
    jurisdiction: str
    taluka: str | None = None
    default_assignee: str | None = None
    priority: int
    is_primary: bool
    is_active: bool

    @classmethod
    def from_pair(
        cls,
        mapping: CategoryDepartmentMappingRecord,
        department: DepartmentRecord,
    ) -> CategoryMappingSummary:
        """Build mapping summary from domain pair."""
        return cls(
            department_code=department.department_code,
            department_name=department.department_name,
            jurisdiction=department.jurisdiction,
            taluka=department.taluka,
            default_assignee=mapping.default_assignee,
            priority=mapping.priority,
            is_primary=mapping.is_primary,
            is_active=mapping.is_active,
        )


class CategoryDetailResponse(BaseModel):
    """Detailed category lookup response with subcategories and mappings."""

    items: list[CategoryItemResponse]
    mappings: list[CategoryMappingSummary]


class DepartmentListResponse(BaseModel):
    """Paginated department directory response."""

    items: list[DepartmentItemResponse]
    limit: int
    offset: int
    has_more: bool


class CsvValidationErrorItem(BaseModel):
    """Row-level CSV validation diagnostic."""

    dataset: Literal["departments", "categories", "mappings"]
    row_number: int
    field: str
    message: str


class MasterDataImportRequest(BaseModel):
    """Request payload for CSV validation or atomic import."""

    model_config = ConfigDict(extra="forbid")

    departments_csv: str | None = Field(default=None, max_length=25_000_000)
    categories_csv: str | None = Field(default=None, max_length=25_000_000)
    mappings_csv: str | None = Field(default=None, max_length=25_000_000)
    source_version: str = Field(default="institutional-v1", min_length=1, max_length=64)
    update_strategy: Literal["preserve_existing", "overwrite"] = "preserve_existing"
    dry_run: bool = False


class MasterDataImportSummary(BaseModel):
    """Structured outcome report from CSV validation or import execution."""

    valid: bool
    dry_run: bool
    applied: bool
    source_version: str
    update_strategy: Literal["preserve_existing", "overwrite"]
    departments_parsed: int = 0
    categories_parsed: int = 0
    mappings_parsed: int = 0
    departments_created: int = 0
    departments_updated: int = 0
    departments_unchanged: int = 0
    categories_created: int = 0
    categories_updated: int = 0
    categories_unchanged: int = 0
    mappings_created: int = 0
    mappings_updated: int = 0
    mappings_unchanged: int = 0
    errors: list[CsvValidationErrorItem] = Field(default_factory=list)
