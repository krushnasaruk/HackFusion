"""PostgreSQL integration, concurrency, RBAC, and E2E tests for the Assignment Engine."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from pgserver.postgres_server import get_server
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from app.api.container import build_default_container
from app.channels.telegram.handlers import IncomingTelegramEvent, IncomingTelegramEventType
from app.core.config import Settings
from app.core.security import ActorContext
from app.database.url import build_asyncpg_engine_config
from app.main import create_app
from app.models.assignment import DepartmentOfficerRecord
from app.models.enums import Channel, Language, Role, RoutingStatus, UrgencyLevel
from app.schemas.master_data import MasterDataImportRequest
from tests.conftest import StubAuthVerifier
from tests.integration.pg_reset import reset_tables_for_test

pytestmark = pytest.mark.integration

BACKEND_DIR = Path(__file__).resolve().parents[2]
ROOT_DIR = BACKEND_DIR.parent


def _migrate_to(pg_uri: str, target: str) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", pg_uri)
    if target.startswith("-") or target == "0010_phase4_activation_features":
        command.downgrade(cfg, target)
    else:
        command.upgrade(cfg, target)


@pytest.fixture(scope="module")
def pg_assign_uri(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """Isolated PostgreSQL server verifying 0011 upgrade/downgrade cycle."""
    data_dir = tmp_path_factory.mktemp("pg_assign")
    server = get_server(str(data_dir))
    uri = server.get_uri()
    _migrate_to(uri, "head")
    try:
        yield uri
    finally:
        server.cleanup()


@pytest.fixture
async def pg_assign_settings(pg_assign_uri: str) -> AsyncIterator[Settings]:
    """Isolated PostgreSQL Settings; resets mutable tables between tests cleanly."""
    settings = Settings.for_testing(
        database_url=pg_assign_uri,
        persistence_backend="postgres",
        database_pool_size=6,
        database_max_overflow=6,
    )
    yield settings
    dsn, args = build_asyncpg_engine_config(pg_assign_uri)
    engine = create_async_engine(dsn, connect_args=args)
    try:
        async with engine.begin() as conn:
            await reset_tables_for_test(
                conn,
                "TRUNCATE TABLE complaint_assignments, department_officers, policy_decisions, "
                "category_department_mappings, grievance_categories, departments, complaints, "
                "notifications, proactive_recommendations, conversation_sessions, "
                "webhook_events CASCADE",
            )
    finally:
        await engine.dispose()


def _make_verifier() -> StubAuthVerifier:
    return StubAuthVerifier(
        {
            "student-tok": ActorContext(actor_id="stu-1001", role=Role.STUDENT),
            "acad-off-tok": ActorContext(
                actor_id="synth_officer_academic",
                role=Role.OFFICER,
                department_code="synth_academic_affairs",
            ),
            "acad-off-b-tok": ActorContext(
                actor_id="synth_officer_academic_b",
                role=Role.OFFICER,
                department_code="synth_academic_affairs",
            ),
            "acad-sup-tok": ActorContext(
                actor_id="synth_sup_academic",
                role=Role.SUPERVISOR,
                department_code="synth_academic_affairs",
            ),
            "fac-sup-tok": ActorContext(
                actor_id="synth_sup_facilities",
                role=Role.SUPERVISOR,
                department_code="synth_facilities_maint",
            ),
            "admin-tok": ActorContext(actor_id="admin-1", role=Role.ADMIN),
        }
    )


def _read_dataset(name: str) -> str:
    return (ROOT_DIR / "datasets" / name).read_text(encoding="utf-8")


async def test_migration_0011_downgrade_and_reupgrade(pg_assign_uri: str) -> None:
    """Verify 0011 migration applies cleanly, downgrades to 0010, and upgrades back to 0011."""
    await asyncio.to_thread(_migrate_to, pg_assign_uri, "0010_phase4_activation_features")
    await asyncio.to_thread(_migrate_to, pg_assign_uri, "head")
    dsn, args = build_asyncpg_engine_config(pg_assign_uri)
    engine = create_async_engine(dsn, connect_args=args)
    try:
        async with engine.connect() as conn:
            rev = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
            assert rev == "0011_assignment_engine"
            tables = {
                row[0]
                for row in (
                    await conn.execute(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                    )
                ).all()
            }
            assert "department_officers" in tables
            assert "complaint_assignments" in tables
    finally:
        await engine.dispose()


def test_postgres_csv_import_e2e_routing_load_balance_reclassify_and_rbac(
    pg_assign_settings: Settings,
) -> None:
    """E2E PostgreSQL verification of CSV import, Telegram+Web intake, load-balancing, and RBAC."""
    container = build_default_container(pg_assign_settings)
    object.__setattr__(container, "auth_verifier", _make_verifier())
    app = create_app(settings=pg_assign_settings, container=container)

    with TestClient(app) as client:
        # 1. Import synthetic master data & officer directory (twice for idempotency!)
        master_payload = {
            "source_version": "synthetic-demo-v1",
            "departments_csv": _read_dataset("department_directory.csv"),
            "categories_csv": _read_dataset("grievance_category_master.csv"),
            "mappings_csv": _read_dataset("category_department_mappings.csv"),
        }
        imp1 = client.post(
            "/api/v1/admin/master-data/import",
            headers={"Authorization": "Bearer admin-tok"},
            json=master_payload,
        )
        assert imp1.status_code == 200
        assert imp1.json()["valid"] is True

        officers_csv = _read_dataset("department_officers.csv")
        off1 = client.post(
            "/api/v1/admin/officers/import-csv",
            headers={"Authorization": "Bearer admin-tok"},
            json={"csv_text": officers_csv},
        )
        assert off1.status_code == 200
        assert off1.json()["officers_upserted"] == 15

        # Re-import must be idempotent without duplicates
        off2 = client.post(
            "/api/v1/admin/officers/import-csv",
            headers={"Authorization": "Bearer admin-tok"},
            json={"csv_text": officers_csv},
        )
        assert off2.status_code == 200
        assert off2.json()["officers_upserted"] == 15

        # Non-admin denied officer import & upsert
        assert (
            client.post(
                "/api/v1/admin/officers/import-csv",
                headers={"Authorization": "Bearer acad-sup-tok"},
                json={"csv_text": officers_csv},
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/api/v1/staff/officers",
                headers={"Authorization": "Bearer student-tok"},
            ).status_code
            == 403
        )

        # 2. Submit Web grievance -> automatically routed to Academic Affairs + least-loaded officer
        web1 = client.post(
            "/api/v1/complaints",
            headers={"Authorization": "Bearer student-tok"},
            json={
                "originating_channel": "web",
                "channel_user_ref": "stu-1001",
                "language": "en",
                "category_code": "academic_support",
                "description": "Timetable clash between two mandatory lab sessions.",
                "location": "Main Academic Wing",
                "urgency": "high",
                "confirmed_by_submitter": True,
                "idempotency_key": "pg-e2e-web-1",
            },
        )
        assert web1.status_code == 201
        web_cid = web1.json()["complaint_id"]

        detail1 = client.get(
            f"/api/v1/staff/complaints/{web_cid}",
            headers={"Authorization": "Bearer admin-tok"},
        )
        assert detail1.status_code == 200
        d1 = detail1.json()
        assert d1["assigned_department_code"] == "synth_academic_affairs"
        assert d1["assigned_officer_id"] == "synth_officer_academic"
        assert d1["routing_status"] == "assigned"
        assert len(d1["assignment_history"]) == 1

        # 3. Second academic grievance via Telegram intake on the same TestClient portal loop!
        assert client.portal is not None
        tg_res = client.portal.call(
            lambda: container.telegram_handler.handle_event(
                IncomingTelegramEvent(
                    event_type=IncomingTelegramEventType.TEXT,
                    chat_id="555001",
                    user_key="555001",
                    text="Laboratory computers in Main Academic Wing need timetable scheduling.",
                )
            )
        )
        assert tg_res is not None
        tg_comp = client.portal.call(
            lambda: container.intake_service.submit_confirmed_complaint(
                originating_channel=Channel.TELEGRAM,
                channel_user_ref="555001",
                language=Language.EN,
                category_code="academic_support",
                description="Exam hall allocation clarification requested for Main Wing.",
                location="Main Academic Wing",
                urgency=UrgencyLevel.NORMAL,
                classification_confidence=0.96,
                idempotency_key="tg-update-910002",
            )
        )
        assert tg_comp.assigned_department_code == "synth_academic_affairs"
        assert tg_comp.assigned_officer_id == "synth_officer_academic_b"
        assert tg_comp.routing_status == RoutingStatus.ASSIGNED

        # 4. Cross-department isolation verified on HTTP endpoints
        assert (
            client.get(
                f"/api/v1/staff/complaints/{web_cid}",
                headers={"Authorization": "Bearer fac-sup-tok"},
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/api/v1/staff/workloads?department_code=synth_academic_affairs",
                headers={"Authorization": "Bearer fac-sup-tok"},
            ).status_code
            == 403
        )

        # 5. Reassign -> Unassign -> Reclassify workflow via API
        reassign = client.post(
            f"/api/v1/complaints/{web_cid}/assign",
            headers={"Authorization": "Bearer acad-sup-tok"},
            json={
                "department_code": "synth_academic_affairs",
                "officer_id": "synth_officer_academic_b",
                "reason": "Moving to Officer B for load balancing.",
                "internal_remark": "Checked in PostgreSQL integration test.",
                "expected_version": d1["version"],
            },
        )
        assert reassign.status_code == 200
        assert reassign.json()["assigned_officer_id"] == "synth_officer_academic_b"

        unassign = client.post(
            f"/api/v1/complaints/{web_cid}/unassign-officer",
            headers={"Authorization": "Bearer acad-sup-tok"},
            json={"reason": "Officer reassignment pending review."},
        )
        assert unassign.status_code == 200
        assert unassign.json()["assigned_officer_id"] is None
        assert unassign.json()["assigned_department_code"] == "synth_academic_affairs"

        reclassify = client.post(
            f"/api/v1/complaints/{web_cid}/reclassify",
            headers={"Authorization": "Bearer admin-tok"},
            json={
                "category_code": "facilities_maintenance",
                "reason": "Root issue is classroom AC maintenance, not academic scheduling.",
            },
        )
        assert reclassify.status_code == 200
        assert reclassify.json()["assigned_department_code"] == "synth_facilities_maint"
        assert reclassify.json()["assigned_officer_id"] == "synth_officer_facilities"

        hist = client.get(
            f"/api/v1/complaints/{web_cid}/assignments",
            headers={"Authorization": "Bearer admin-tok"},
        )
        assert hist.status_code == 200
        assert [h["assignment_source"] for h in hist.json()["items"]] == [
            "automatic_policy",
            "manual_supervisor",
            "officer_unassigned",
            "automatic_reclassification",
        ]

        # 6. Check workloads telemetry reflects actual active counts
        wk = client.get(
            "/api/v1/staff/workloads",
            headers={"Authorization": "Bearer admin-tok"},
        )
        assert wk.status_code == 200
        dept_map = {d["department_code"]: d for d in wk.json()["departments"]}
        assert dept_map["synth_facilities_maint"]["total_active_complaints"] == 1
        assert dept_map["synth_academic_affairs"]["total_active_complaints"] == 1


async def test_postgres_concurrent_capacity_and_unmapped_pending_routing(
    pg_assign_settings: Settings,
) -> None:
    """Verify PostgreSQL row locks enforce capacity & inactive dept goes pending_routing."""
    container = build_default_container(pg_assign_settings)
    try:
        # Seed synth_academic_affairs (1 single-slot officer) + inactive synth_hostel_dining
        now = container.clock.now_utc()
        summary = await container.master_data_service.validate_or_import(
            MasterDataImportRequest(
                source_version="pg-conc-test",
                departments_csv="\n".join(
                    [
                        "department_code,department_name,jurisdiction,taluka,description,is_active",
                        "synth_academic_affairs,Synthetic Academic Affairs,"
                        "Campus,Taluka A,Desc,true",
                        "synth_hostel_dining,Synthetic Hostel Inactive,Campus,Taluka A,Desc,false",
                    ]
                ),
                categories_csv="\n".join(
                    [
                        "category_code,category_name,subcategory_code,subcategory_name,"
                        "department_code,is_sensitive,requires_identity_hiding,"
                        "requires_human_review,auto_resolution_allowed,default_sla_days,is_active",
                        "academic_support,Academic & Classes,,,synth_academic_affairs,"
                        "false,false,false,false,3,true",
                        "hostel_dining,Hostel & Dining,,,synth_hostel_dining,"
                        "false,false,false,false,2,true",
                    ]
                ),
                mappings_csv="\n".join(
                    [
                        "category_code,department_code,priority,is_primary,is_active,"
                        "default_assignee",
                        "academic_support,synth_academic_affairs,1,true,true,single_slot_off",
                        "hostel_dining,synth_hostel_dining,1,true,true,",
                    ]
                ),
            ),
            actor_id="admin-1",
        )
        assert summary.valid is True
        await container.assignment_repository.upsert_officers(
            (
                DepartmentOfficerRecord(
                    id=uuid4(),
                    officer_id="single_slot_off",
                    display_name="Single Slot Officer",
                    department_code="synth_academic_affairs",
                    jurisdiction="Campus",
                    taluka="Taluka A",
                    category_specializations=("academic_support",),
                    is_supervisor=False,
                    is_active=True,
                    is_available=True,
                    max_active_workload=1,
                    source_version="pg-conc-test",
                    created_at=now,
                    updated_at=now,
                ),
            )
        )

        c1, c2 = await asyncio.gather(
            container.intake_service.submit_confirmed_complaint(
                originating_channel=Channel.WEB,
                channel_user_ref="pg-race-1",
                language=Language.EN,
                category_code="academic_support",
                description="PostgreSQL concurrent lock test complaint one.",
                location="Campus Room 1",
                urgency=UrgencyLevel.NORMAL,
                classification_confidence=0.95,
            ),
            container.intake_service.submit_confirmed_complaint(
                originating_channel=Channel.TELEGRAM,
                channel_user_ref="pg-race-2",
                language=Language.EN,
                category_code="academic_support",
                description="PostgreSQL concurrent lock test complaint two.",
                location="Campus Room 2",
                urgency=UrgencyLevel.NORMAL,
                classification_confidence=0.95,
            ),
        )
        statuses = sorted([c1.routing_status.value, c2.routing_status.value])
        assert statuses == ["assigned", "awaiting_officer"]

        # Unmapped / inactive department complaint lands safely in pending_routing
        unmapped = await container.intake_service.submit_confirmed_complaint(
            originating_channel=Channel.WEB,
            channel_user_ref="pg-unmapped-1",
            language=Language.EN,
            category_code="hostel_dining",
            description="Hostel water issue while department is inactive.",
            location="Hostel Block B",
            urgency=UrgencyLevel.HIGH,
            classification_confidence=0.95,
        )
        assert unmapped.assigned_department_code is None
        assert unmapped.assigned_officer_id is None
        assert unmapped.routing_status == RoutingStatus.PENDING_ROUTING
        assert "no_department_mapping" in (unmapped.routing_failure_reason or "")
    finally:
        await container.aclose()
