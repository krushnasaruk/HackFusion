"""PostgreSQL integration tests for Phase 4 master data, CSV import, policy engine, and RBAC."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from pgserver.postgres_server import get_server
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from app.api.container import build_default_container
from app.channels.telegram.handlers import IncomingTelegramEvent, IncomingTelegramEventType
from app.core.config import Settings
from app.core.security import ActorContext
from app.database.tables import policy_decisions_table
from app.database.url import build_asyncpg_engine_config
from app.main import create_app
from app.models.enums import Channel, Environment, Role
from tests.conftest import StubAuthVerifier
from tests.integration.pg_reset import reset_tables_for_test

pytestmark = pytest.mark.integration

BACKEND_DIR = Path(__file__).resolve().parents[2]

SYNTHETIC_DEPTS_CSV = "\n".join(
    [
        "department_code,department_name,description,jurisdiction,taluka,is_active,"
        "contact_channel_metadata,mock_webhook_endpoint",
        "dept_hostel,Hostel Welfare Directorate,Synthetic hostel maintenance office,"
        'District-North,Taluka-A,true,"{""desk"":""hostel""}",mock://webhooks/hostel',
        "dept_icc,Internal Complaints Committee,Synthetic confidential review cell,"
        'District-North,,true,"{""desk"":""icc""}",mock://webhooks/icc',
    ]
)

SYNTHETIC_CATS_CSV = "\n".join(
    [
        "category_code,category_name,subcategory_code,subcategory_name,department_code,"
        "secondary_department_codes,default_assignee,priority,is_primary,is_sensitive,"
        "requires_identity_hiding,requires_human_review,auto_resolution_allowed,"
        "default_sla_days,is_active,description",
        "hostel_maintenance,Hostel Maintenance,water_supply,Water Supply Disruption,"
        "dept_hostel,dept_icc,warden_hidden_identity,10,true,false,false,false,true,3,true,"
        "Synthetic routine category",
        "campus_safety,Campus Safety & Conduct,harassment_report,Harassment Report,"
        "dept_icc,dept_hostel,icc_chair_pii,1,true,true,true,true,false,2,true,"
        "Synthetic sensitive category",
    ]
)


def _migrate_head(pg_uri: str) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", pg_uri)
    command.upgrade(cfg, "head")


@pytest.fixture(scope="module")
def pg_phase4_uri(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """Isolated migrated local PostgreSQL cluster for Phase 4 integration tests."""
    data_dir = tmp_path_factory.mktemp("pg_phase4")
    server = get_server(str(data_dir))
    uri = server.get_uri()
    _migrate_head(uri)
    try:
        yield uri
    finally:
        server.cleanup()


@pytest.fixture
async def pg_phase4_settings(pg_phase4_uri: str) -> AsyncIterator[Settings]:
    """Isolated Settings bound to local PostgreSQL; resets dynamic tables between tests."""
    settings = Settings.for_testing(
        database_url=pg_phase4_uri,
        persistence_backend="postgres",
        database_pool_size=5,
        database_max_overflow=5,
    )
    yield settings
    dsn, args = build_asyncpg_engine_config(pg_phase4_uri)
    engine = create_async_engine(dsn, connect_args=args)
    try:
        async with engine.begin() as conn:
            await reset_tables_for_test(
                conn,
                "TRUNCATE TABLE policy_decisions, category_department_mappings, "
                "grievance_categories, departments, complaints, conversation_sessions CASCADE",
            )
            await conn.execute(text("DELETE FROM policy_versions WHERE version <> '2026.1.0'"))
            await conn.execute(
                text("UPDATE policy_versions SET is_active = true WHERE version = '2026.1.0'")
            )
    finally:
        await engine.dispose()


def _make_verifier() -> StubAuthVerifier:
    return StubAuthVerifier(
        {
            "student-tok": ActorContext(actor_id="stu-1001", role=Role.STUDENT),
            "student2-tok": ActorContext(actor_id="stu-2002", role=Role.STUDENT),
            "officer-tok": ActorContext(actor_id="off-1", role=Role.OFFICER),
            "supervisor-tok": ActorContext(actor_id="sup-1", role=Role.SUPERVISOR),
            "admin-tok": ActorContext(actor_id="adm-1", role=Role.ADMIN),
            "ai-tok": ActorContext(actor_id="triage-agent-1", role=Role.AI_SYSTEM),
        }
    )


async def test_phase4_postgres_import_rbac_policy_versioning_and_immutability(
    pg_phase4_settings: Settings,
) -> None:
    container = build_default_container(pg_phase4_settings)
    object.__setattr__(container, "auth_verifier", _make_verifier())
    app = create_app(settings=pg_phase4_settings, container=container)

    with TestClient(app) as client:
        # 1. Fail-closed auth & strict RBAC before import
        assert client.get("/api/v1/categories").status_code == 401
        assert (
            client.get(
                "/api/v1/departments",
                headers={"Authorization": "Bearer student-tok"},
            ).status_code
            == 403
        )
        for non_admin in ("student-tok", "officer-tok", "supervisor-tok", "ai-tok"):
            assert (
                client.post(
                    "/api/v1/admin/master-data/import",
                    headers={"Authorization": f"Bearer {non_admin}"},
                    json={
                        "departments_csv": SYNTHETIC_DEPTS_CSV,
                        "categories_csv": SYNTHETIC_CATS_CSV,
                    },
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/v1/policy/versions",
                    headers={"Authorization": f"Bearer {non_admin}"},
                    json={"version": "2026.9.9", "confidence_threshold": 0.5},
                ).status_code
                == 403
            )
        assert (
            client.post(
                "/api/v1/policy/evaluate",
                headers={"Authorization": "Bearer student-tok"},
                json={"category_code": "hostel_dining"},
            ).status_code
            == 403
        )

        # 2. Pre-import category listing exposes temporary Phase 2 catalogue cleanly
        pre_cats = client.get(
            "/api/v1/categories",
            headers={"Authorization": "Bearer student-tok"},
        )
        assert pre_cats.status_code == 200
        assert pre_cats.json()["items"][0]["is_temporary"] is True

        # 3. Create legacy Phase 2 complaint BEFORE institutional CSV import
        legacy_complaint = client.post(
            "/api/v1/complaints",
            headers={"Authorization": "Bearer student-tok"},
            json={
                "originating_channel": "web",
                "channel_user_ref": "stu-1001",
                "language": "en",
                "category_code": "hostel_dining",
                "description": "Legacy dining complaint submitted prior to CSV import.",
                "location": "Mess Hall",
                "urgency": "normal",
                "confirmed_by_submitter": True,
                "idempotency_key": "legacy-before-import",
            },
        )
        assert legacy_complaint.status_code == 201
        legacy_id = legacy_complaint.json()["complaint_id"]

        # 4. Dry-run validate & transactional PostgreSQL CSV import by ADMIN
        dry = client.post(
            "/api/v1/admin/master-data/validate",
            headers={"Authorization": "Bearer admin-tok"},
            json={
                "departments_csv": SYNTHETIC_DEPTS_CSV,
                "categories_csv": SYNTHETIC_CATS_CSV,
                "source_version": "synthetic-pg-v1",
            },
        )
        assert dry.status_code == 200
        assert dry.json()["valid"] is True
        assert dry.json()["dry_run"] is True
        assert dry.json()["applied"] is False

        imported = client.post(
            "/api/v1/admin/master-data/import",
            headers={"Authorization": "Bearer admin-tok"},
            json={
                "departments_csv": SYNTHETIC_DEPTS_CSV,
                "categories_csv": SYNTHETIC_CATS_CSV,
                "source_version": "synthetic-pg-v1",
            },
        )
        assert imported.status_code == 200
        assert imported.json()["categories_created"] == 2
        assert imported.json()["departments_created"] == 2
        assert imported.json()["mappings_created"] == 4

        # Repeat identical import is idempotent; conflicting overwrite is rejected cleanly
        repeat = client.post(
            "/api/v1/admin/master-data/import",
            headers={"Authorization": "Bearer admin-tok"},
            json={
                "departments_csv": SYNTHETIC_DEPTS_CSV,
                "categories_csv": SYNTHETIC_CATS_CSV,
                "source_version": "synthetic-pg-v1",
            },
        )
        assert repeat.status_code == 200
        assert repeat.json()["categories_unchanged"] == 2
        assert repeat.json()["departments_unchanged"] == 2

        conflict = client.post(
            "/api/v1/admin/master-data/import",
            headers={"Authorization": "Bearer admin-tok"},
            json={
                "departments_csv": SYNTHETIC_DEPTS_CSV,
                "categories_csv": SYNTHETIC_CATS_CSV.replace(",3,true,", ",7,true,"),
                "source_version": "synthetic-pg-v2",
            },
        )
        assert conflict.status_code == 409

        # Invalid CSV batch fails with 422 and leaves existing categories intact
        invalid_res = client.post(
            "/api/v1/admin/master-data/import",
            headers={"Authorization": "Bearer admin-tok"},
            json={
                "departments_csv": "department_code,department_name\nx,y\n",
                "source_version": "bad-v1",
            },
        )
        assert invalid_res.status_code == 422

        # 5. RBAC assignee hiding on category detail & staff access to departments
        stu_detail = client.get(
            "/api/v1/categories/campus_safety",
            headers={"Authorization": "Bearer student-tok"},
        )
        assert stu_detail.status_code == 200
        assert stu_detail.json()["mappings"][0]["default_assignee"] is None

        off_detail = client.get(
            "/api/v1/categories/campus_safety",
            headers={"Authorization": "Bearer officer-tok"},
        )
        assert off_detail.status_code == 200
        assert off_detail.json()["mappings"][0]["default_assignee"] == "icc_chair_pii"

        # 6. Historical legacy complaint remains readable after master-data import
        read_legacy = client.get(
            f"/api/v1/complaints/{legacy_id}?originating_channel=web",
            headers={"Authorization": "Bearer student-tok"},
        )
        assert read_legacy.status_code == 200
        assert read_legacy.json()["category_code"] == "hostel_dining"

        # 7. Policy evaluation & historical decision immutability across version updates
        eval_v1 = client.post(
            "/api/v1/policy/evaluate",
            headers={"Authorization": "Bearer ai-tok"},
            json={
                "category_code": "hostel_maintenance",
                "subcategory_code": "water_supply",
                "jurisdiction": "District-North",
                "taluka": "Taluka-A",
                "classification_confidence": 0.85,
                "requesting_component_id": "triage_classifier_v1",
            },
        )
        assert eval_v1.status_code == 200
        v1_body = eval_v1.json()
        assert v1_body["policy_version"] == "2026.1.0"
        assert v1_body["requires_human_review"] is False
        assert v1_body["auto_resolution_allowed"] is True
        assert "auto_reject_complaint" in v1_body["blocked_actions"]
        decision_id_v1 = v1_body["decision_id"]

        # Admin publishes stricter policy 2026.2.0
        new_ver = client.post(
            "/api/v1/policy/versions",
            headers={"Authorization": "Bearer admin-tok"},
            json={
                "version": "2026.2.0",
                "confidence_threshold": 0.95,
                "default_human_review": True,
                "activate": True,
            },
        )
        assert new_ver.status_code == 201

        eval_v2 = client.post(
            "/api/v1/policy/evaluate",
            headers={"Authorization": "Bearer officer-tok"},
            json={
                "category_code": "hostel_maintenance",
                "subcategory_code": "water_supply",
                "jurisdiction": "District-North",
                "taluka": "Taluka-A",
                "classification_confidence": 0.85,
            },
        )
        assert eval_v2.status_code == 200
        assert eval_v2.json()["policy_version"] == "2026.2.0"
        assert eval_v2.json()["requires_human_review"] is True

        # Original decision fetched later stays unchanged under 2026.1.0
        hist = client.get(
            f"/api/v1/policy/decisions/{decision_id_v1}",
            headers={"Authorization": "Bearer officer-tok"},
        )
        assert hist.status_code == 200
        assert hist.json()["policy_version"] == "2026.1.0"
        assert hist.json()["confidence_threshold"] == 0.75
        assert hist.json()["requires_human_review"] is False

        # Sensitive decision shields protected requester actor reference
        eval_sens = client.post(
            "/api/v1/policy/evaluate",
            headers={"Authorization": "Bearer officer-tok"},
            json={"category_code": "campus_safety", "classification_confidence": 0.99},
        )
        assert eval_sens.status_code == 200
        assert eval_sens.json()["sensitive"] is True
        assert eval_sens.json()["requires_human_review"] is True
        assert eval_sens.json()["auto_resolution_allowed"] is False
        assert eval_sens.json()["requested_by_actor_id"] != "off-1"

        # 8. Department lookups, policy version listing, and explicit overwrite handoff
        depts_res = client.get(
            "/api/v1/departments?jurisdiction=District-North&taluka=Taluka-A",
            headers={"Authorization": "Bearer officer-tok"},
        )
        assert depts_res.status_code == 200
        assert {d["department_code"] for d in depts_res.json()["items"]} == {
            "dept_hostel",
            "dept_icc",
        }
        dept_one = client.get(
            "/api/v1/departments/dept_icc",
            headers={"Authorization": "Bearer officer-tok"},
        )
        assert dept_one.status_code == 200
        assert dept_one.json()["mock_webhook_endpoint"] == "mock://webhooks/icc"

        versions_res = client.get(
            "/api/v1/policy/versions",
            headers={"Authorization": "Bearer officer-tok"},
        )
        assert versions_res.status_code == 200
        assert versions_res.json()["items"][0]["version"] == "2026.2.0"

        swapped_mappings_csv = "\n".join(
            [
                "category_code,subcategory_code,department_code,default_assignee,priority,"
                "is_primary,is_active",
                "hostel_maintenance,water_supply,dept_icc,icc_chair,5,true,true",
                "hostel_maintenance,water_supply,dept_hostel,warden,20,false,true",
            ]
        )
        overwrite_res = client.post(
            "/api/v1/admin/master-data/import",
            headers={"Authorization": "Bearer admin-tok"},
            json={
                "mappings_csv": swapped_mappings_csv,
                "source_version": "synthetic-pg-v3",
                "update_strategy": "overwrite",
            },
        )
        assert overwrite_res.status_code == 200
        assert overwrite_res.json()["mappings_updated"] == 2
        swapped_detail = client.get(
            "/api/v1/categories/hostel_maintenance",
            headers={"Authorization": "Bearer officer-tok"},
        )
        assert swapped_detail.status_code == 200
        assert swapped_detail.json()["mappings"][0]["department_code"] == "dept_icc"
        assert swapped_detail.json()["mappings"][0]["is_primary"] is True


async def test_complaint_and_telegram_integration_with_sensitive_policy_and_db_guards(
    pg_phase4_settings: Settings,
) -> None:
    """Verify Telegram & Complaint API run deterministic policy & fail-closed DB constraints."""
    container = build_default_container(pg_phase4_settings)
    object.__setattr__(container, "auth_verifier", _make_verifier())
    app = create_app(settings=pg_phase4_settings, container=container)

    with TestClient(app) as client:
        assert (
            client.post(
                "/api/v1/admin/master-data/import",
                headers={"Authorization": "Bearer admin-tok"},
                json={
                    "departments_csv": SYNTHETIC_DEPTS_CSV,
                    "categories_csv": SYNTHETIC_CATS_CSV,
                    "source_version": "synthetic-tg-v1",
                },
            ).status_code
            == 200
        )

    # Full Telegram guided workflow selecting newly imported institutional sensitive category
    handler = container.telegram_handler
    uid = "99001122"
    secret_complaint = "Confidential harassment grievance that must never appear in audit logs."

    await handler.handle_event(
        IncomingTelegramEvent(
            user_key=uid,
            chat_id=uid,
            event_type=IncomingTelegramEventType.COMMAND,
            command="start",
        )
    )
    await handler.handle_event(
        IncomingTelegramEvent(
            user_key=uid,
            chat_id=uid,
            event_type=IncomingTelegramEventType.CALLBACK,
            callback_data="lang:en",
        )
    )
    await handler.handle_event(
        IncomingTelegramEvent(
            user_key=uid,
            chat_id=uid,
            event_type=IncomingTelegramEventType.TEXT,
            text=secret_complaint,
        )
    )
    await handler.handle_event(
        IncomingTelegramEvent(
            user_key=uid,
            chat_id=uid,
            event_type=IncomingTelegramEventType.CALLBACK,
            callback_data="cat:campus_safety",
        )
    )
    await handler.handle_event(
        IncomingTelegramEvent(
            user_key=uid,
            chat_id=uid,
            event_type=IncomingTelegramEventType.TEXT,
            text="Administrative Block",
        )
    )
    await handler.handle_event(
        IncomingTelegramEvent(
            user_key=uid,
            chat_id=uid,
            event_type=IncomingTelegramEventType.CALLBACK,
            callback_data="urg:urgent",
        )
    )
    res = await handler.handle_event(
        IncomingTelegramEvent(
            user_key=uid,
            chat_id=uid,
            event_type=IncomingTelegramEventType.CALLBACK,
            callback_data="action:confirm",
        )
    )
    assert "HF-" in res[0].text

    complaints = await container.complaint_repository.list_by_channel_user(
        originating_channel=Channel.TELEGRAM,
        channel_user_ref=uid,
    )
    assert len(complaints) == 1
    decisions = await container.policy_repository.list_decisions_for_complaint(
        complaints[0].complaint_id
    )
    assert len(decisions) == 1
    assert decisions[0].sensitive is True
    assert decisions[0].identity_hiding_required is True
    assert decisions[0].requires_human_review is True
    assert decisions[0].auto_resolution_allowed is False
    assert uid not in (decisions[0].protected_identity_preview or "")

    # Verify audit records exist and do NOT contain raw description or raw Telegram UID
    audits = await container.audit_sink.list_entries(complaint_id=decisions[0].complaint_id)
    actions = {a.action for a in audits}
    assert {
        "complaint_submitted",
        "policy_evaluated",
        "complaint_routed_awaiting_officer",
        "notification_sent",
    }.issubset(actions)
    for entry in audits:
        assert "description" not in entry.metadata
        assert secret_complaint not in str(entry.metadata)
        assert uid not in str(entry.metadata)

    # Verify PostgreSQL immutability trigger & check constraints directly on DB
    assert container.database_manager is not None
    async with container.database_manager.session_scope() as (session, _):
        with pytest.raises(DBAPIError, match="immutable"):
            await session.execute(policy_decisions_table.update().values(sensitive=False))
    async with container.database_manager.session_scope() as (session, _):
        with pytest.raises(DBAPIError, match="immutable"):
            await session.execute(policy_decisions_table.delete())
    async with container.database_manager.session_scope() as (session, _):
        with pytest.raises(DBAPIError, match="ck_policy_decisions_never_auto_reject"):
            await session.execute(
                policy_decisions_table.insert().values(
                    decision_id=uuid4(),
                    complaint_id=decisions[0].complaint_id,
                    policy_version="2026.1.0",
                    category_code="campus_safety",
                    confidence_threshold=0.75,
                    requires_human_review=True,
                    identity_hiding_required=False,
                    sensitive=False,
                    auto_resolution_allowed=False,
                    permitted_actions=["auto_reject_complaint"],
                    blocked_actions=[],
                    decision_reasons=["tamper"],
                    requested_by_actor_id="bad",
                    requested_by_actor_type="system",
                    evaluated_by_component="tamper",
                    created_at=decisions[0].created_at,
                )
            )
    await container.aclose()


def test_policy_endpoints_fail_closed_during_db_outage() -> None:
    """When PostgreSQL is unreachable, policy evaluate returns 503 without leaking secrets."""
    secret_dsn = "postgresql+asyncpg://postgres:hidden_pw_4@127.0.0.1:59998/hackfusion"
    settings = Settings(
        _env_file=None,
        environment=Environment.PRODUCTION,
        debug=False,
        cors_allowed_origins=["https://portal.example.edu"],
        database_url=SecretStr(secret_dsn),
        database_ssl_mode="require",
        database_connect_timeout=1.0,
    )
    container = build_default_container(settings)
    object.__setattr__(container, "auth_verifier", _make_verifier())
    app = create_app(settings=settings, container=container)

    with TestClient(app) as client:
        res = client.post(
            "/api/v1/policy/evaluate",
            headers={"Authorization": "Bearer officer-tok"},
            json={"category_code": "hostel_dining"},
        )
    assert res.status_code == 503
    assert "hidden_pw_4" not in res.text
    assert "59998" not in res.text
