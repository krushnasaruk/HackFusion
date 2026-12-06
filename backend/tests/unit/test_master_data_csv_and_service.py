"""Unit tests for institutional CSV validation, dry-run, idempotency, and master-data service."""

from __future__ import annotations

import pytest

from app.core.config import Settings
from app.core.errors import ConflictError, ValidationAppError
from app.infrastructure.audit import InMemoryAuditSink
from app.infrastructure.complaint_repository import InMemoryCategoryRepository
from app.infrastructure.master_data_repository import InMemoryMasterDataRepository
from app.models.enums import Language
from app.schemas.master_data import MasterDataImportRequest
from app.services.master_data_service import MasterDataService
from tests.conftest import FixedClock

pytestmark = pytest.mark.unit

SAMPLE_DEPARTMENTS_CSV = "\n".join(
    [
        "department_code,department_name,description,jurisdiction,taluka,"
        "is_active,contact_channel_metadata,mock_webhook_endpoint",
        "dept_hostel,Hostel Welfare Directorate,Synthetic hostel maintenance office,"
        'District-North,Taluka-A,true,"{""desk"":""hostel-helpdesk""}",mock://webhooks/hostel',
        "dept_icc,Internal Complaints Committee,Synthetic confidential review cell,"
        'District-North,,true,"{""desk"":""icc-confidential""}",https://mock.internal.example/icc',
        "dept_sanitation_b,South Sanitation Wing,Synthetic sanitation wing,"
        "District-South,Taluka-B,true,{},",
    ]
)

SAMPLE_CATEGORIES_CSV = "\n".join(
    [
        "category_code,category_name,subcategory_code,subcategory_name,department_code,"
        "secondary_department_codes,default_assignee,priority,is_primary,is_sensitive,"
        "requires_identity_hiding,requires_human_review,auto_resolution_allowed,"
        "default_sla_days,is_active,description",
        "hostel_maintenance,Hostel Maintenance,water_supply,Water Supply Disruption,"
        "dept_hostel,,hostel_warden_1,10,true,false,false,false,true,3,true,"
        "Synthetic routine category",
        "campus_safety,Campus Safety & Conduct,harassment_report,Harassment Report,"
        "dept_icc,dept_hostel,icc_chair,1,true,true,true,true,false,2,true,"
        "Synthetic sensitive category",
    ]
)


def _build_service() -> tuple[MasterDataService, InMemoryMasterDataRepository, InMemoryAuditSink]:
    settings = Settings.for_testing()
    master_repo = InMemoryMasterDataRepository()
    audit_sink = InMemoryAuditSink()
    service = MasterDataService(
        master_repo=master_repo,
        legacy_category_repo=InMemoryCategoryRepository(),
        audit_sink=audit_sink,
        clock=FixedClock(),
        settings=settings,
    )
    return service, master_repo, audit_sink


async def test_valid_csv_import_dry_run_idempotency_and_queries() -> None:
    service, _, audit_sink = _build_service()

    # Pre-import list exposes explicitly marked temporary Phase 2 catalogue.
    pre_list = await service.list_categories()
    assert len(pre_list.items) == 5
    assert all(item.is_temporary for item in pre_list.items)

    # Dry-run previews creation counts without mutating repository or audit.
    preview = await service.validate_or_import(
        MasterDataImportRequest(
            departments_csv=SAMPLE_DEPARTMENTS_CSV,
            categories_csv=SAMPLE_CATEGORIES_CSV,
            source_version="synthetic-test-v1",
            dry_run=True,
        ),
        actor_id="admin-1",
    )
    assert preview.valid is True
    assert preview.dry_run is True
    assert preview.applied is False
    assert preview.departments_created == 3
    assert preview.categories_created == 2
    assert (await service.list_categories()).items[0].is_temporary is True

    # Real import persists categories, departments, mappings, and audit log.
    imported = await service.validate_or_import(
        MasterDataImportRequest(
            departments_csv=SAMPLE_DEPARTMENTS_CSV,
            categories_csv=SAMPLE_CATEGORIES_CSV,
            source_version="synthetic-test-v1",
        ),
        actor_id="admin-1",
        request_id="req-import-1",
    )
    assert imported.valid is True
    assert imported.applied is True
    assert imported.departments_created == 3
    assert imported.categories_created == 2
    assert imported.mappings_created == 3

    # Queries support pagination, category detail, and jurisdiction/taluka filters.
    cats = await service.list_categories(limit=1, offset=0)
    assert len(cats.items) == 1
    assert cats.has_more is True
    assert cats.items[0].is_temporary is False

    safety_detail = await service.get_category_detail("campus_safety")
    assert len(safety_detail.items) == 1
    assert safety_detail.items[0].is_sensitive is True
    assert [m.department_code for m in safety_detail.mappings] == ["dept_icc", "dept_hostel"]
    assert safety_detail.mappings[0].is_primary is True

    south_depts = await service.list_departments(jurisdiction="District-South", taluka="Taluka-B")
    assert [d.department_code for d in south_depts.items] == ["dept_sanitation_b"]

    # Repeated identical import is completely idempotent under preserve_existing.
    repeat = await service.validate_or_import(
        MasterDataImportRequest(
            departments_csv=SAMPLE_DEPARTMENTS_CSV,
            categories_csv=SAMPLE_CATEGORIES_CSV,
            source_version="synthetic-test-v1",
        ),
        actor_id="admin-1",
    )
    assert repeat.departments_created == 0
    assert repeat.departments_unchanged == 3
    assert repeat.categories_created == 0
    assert repeat.categories_unchanged == 2
    assert repeat.mappings_created == 0
    assert repeat.mappings_unchanged == 3

    audits = await audit_sink.list_entries()
    assert [e.action for e in audits] == ["master_data_imported", "master_data_imported"]
    assert Language.EN.value == "en"


async def test_existing_data_preservation_and_explicit_overwrite() -> None:
    service, _, _ = _build_service()
    await service.validate_or_import(
        MasterDataImportRequest(
            departments_csv=SAMPLE_DEPARTMENTS_CSV,
            categories_csv=SAMPLE_CATEGORIES_CSV,
            source_version="synthetic-test-v1",
        ),
        actor_id="admin-1",
    )

    modified_categories = SAMPLE_CATEGORIES_CSV.replace(",3,true,", ",5,true,")
    # Default preserve_existing rejects silent modifications.
    dry_conflict = await service.validate_or_import(
        MasterDataImportRequest(
            departments_csv=SAMPLE_DEPARTMENTS_CSV,
            categories_csv=modified_categories,
            source_version="synthetic-test-v2",
            update_strategy="preserve_existing",
        ),
        actor_id="admin-1",
        force_dry_run=True,
    )
    assert dry_conflict.valid is False
    assert dry_conflict.errors[0].field == "category_code"

    with pytest.raises(ConflictError, match="already exists"):
        await service.validate_or_import(
            MasterDataImportRequest(
                departments_csv=SAMPLE_DEPARTMENTS_CSV,
                categories_csv=modified_categories,
                source_version="synthetic-test-v2",
                update_strategy="preserve_existing",
            ),
            actor_id="admin-1",
        )

    # Explicit overwrite updates records cleanly.
    overwritten = await service.validate_or_import(
        MasterDataImportRequest(
            departments_csv=SAMPLE_DEPARTMENTS_CSV,
            categories_csv=modified_categories,
            source_version="synthetic-test-v2",
            update_strategy="overwrite",
        ),
        actor_id="admin-1",
    )
    assert overwritten.categories_updated == 1
    assert overwritten.categories_unchanged == 1
    detail = await service.get_category_detail("hostel_maintenance")
    assert detail.items[0].default_sla_days == 5


@pytest.mark.parametrize(
    ("dept_csv", "cat_csv", "expected_field"),
    [
        # Missing required header
        ("department_code,department_name\nd1,Name", None, "header"),
        # Duplicate department codes
        (
            "department_code,department_name,jurisdiction,is_active\n"
            "dept_a,Dept A,North,true\ndept_a,Dept A Dup,North,true\n",
            None,
            "department_code",
        ),
        # Invalid boolean flag
        (
            "department_code,department_name,jurisdiction,is_active\ndept_a,Dept A,North,maybe\n",
            None,
            "is_active",
        ),
        # Invalid SLA value
        (
            "department_code,department_name,jurisdiction,is_active\ndept_a,Dept A,North,true\n",
            "category_code,category_name,subcategory_code,subcategory_name,department_code,"
            "is_sensitive,requires_identity_hiding,requires_human_review,auto_resolution_allowed,"
            "default_sla_days,is_active\n"
            "cat_a,Cat A,,,dept_a,false,false,true,false,0,true\n",
            "default_sla_days",
        ),
        # Duplicate category codes
        (
            "department_code,department_name,jurisdiction,is_active\ndept_a,Dept A,North,true\n",
            "category_code,category_name,subcategory_code,subcategory_name,department_code,"
            "is_sensitive,requires_identity_hiding,requires_human_review,auto_resolution_allowed,"
            "default_sla_days,is_active\n"
            "cat_a,Cat A,sub1,Sub 1,dept_a,false,false,true,false,3,true\n"
            "cat_a,Cat A,sub1,Sub 1,dept_a,false,false,true,false,3,true\n",
            "category_code",
        ),
        # Missing department reference
        (
            "department_code,department_name,jurisdiction,is_active\ndept_a,Dept A,North,true\n",
            "category_code,category_name,subcategory_code,subcategory_name,department_code,"
            "is_sensitive,requires_identity_hiding,requires_human_review,auto_resolution_allowed,"
            "default_sla_days,is_active\n"
            "cat_a,Cat A,,,missing_dept,false,false,true,false,3,true\n",
            "department_code",
        ),
        # Sensitive category trying to bypass human review
        (
            "department_code,department_name,jurisdiction,is_active\ndept_a,Dept A,North,true\n",
            "category_code,category_name,subcategory_code,subcategory_name,department_code,"
            "is_sensitive,requires_identity_hiding,requires_human_review,auto_resolution_allowed,"
            "default_sla_days,is_active\n"
            "cat_sens,Sensitive,,,dept_a,true,true,false,false,3,true\n",
            "policy_flags",
        ),
    ],
)
async def test_invalid_csv_cases_report_row_errors_and_prevent_partial_import(
    dept_csv: str | None,
    cat_csv: str | None,
    expected_field: str,
) -> None:
    service, master_repo, _ = _build_service()

    summary = await service.validate_or_import(
        MasterDataImportRequest(
            departments_csv=dept_csv,
            categories_csv=cat_csv,
            source_version="invalid-test",
        ),
        actor_id="admin-1",
        force_dry_run=True,
    )
    assert summary.valid is False
    assert any(err.field == expected_field for err in summary.errors)

    with pytest.raises(ValidationAppError, match="validation failed"):
        await service.validate_or_import(
            MasterDataImportRequest(
                departments_csv=dept_csv,
                categories_csv=cat_csv,
                source_version="invalid-test",
            ),
            actor_id="admin-1",
        )

    # Atomic rollback / no partial imports.
    assert await master_repo.list_departments() == ()
    assert await master_repo.list_grievance_categories() == ()
