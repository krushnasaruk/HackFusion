"""PostgreSQL integration tests for Phase 5 controlled AI triage API and Telegram flows."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from pgserver.postgres_server import get_server
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from app.ai.providers.mock import MockAIModelProvider
from app.ai.services.ai_triage_service import AITriageService
from app.api.container import build_default_container
from app.channels.telegram.conversation import ConversationState
from app.channels.telegram.handlers import IncomingTelegramEvent, IncomingTelegramEventType
from app.core.config import Settings
from app.core.security import ActorContext
from app.database.url import build_asyncpg_engine_config
from app.main import create_app
from app.models.enums import Role
from tests.conftest import StubAuthVerifier

pytestmark = pytest.mark.integration

BACKEND_DIR = Path(__file__).resolve().parents[2]

PHASE5_DEPTS_CSV = "\n".join(
    [
        "department_code,department_name,description,jurisdiction,taluka,is_active,"
        "contact_channel_metadata,mock_webhook_endpoint",
        "dept_hostel,Hostel Welfare Directorate,Hostel maintenance office,"
        'District-North,Taluka-A,true,"{""desk"":""hostel""}",mock://webhooks/hostel',
        "dept_sanitation,Campus Sanitation Office,Sanitation and waste management,"
        'District-North,Taluka-A,true,"{""desk"":""sanitation""}",mock://webhooks/sanitation',
        "dept_icc,Internal Complaints Committee,Confidential safety review committee,"
        'District-North,,true,"{""desk"":""icc""}",mock://webhooks/icc',
    ]
)

PHASE5_CATS_CSV = "\n".join(
    [
        "category_code,category_name,subcategory_code,subcategory_name,department_code,"
        "secondary_department_codes,default_assignee,priority,is_primary,is_sensitive,"
        "requires_identity_hiding,requires_human_review,auto_resolution_allowed,"
        "default_sla_days,is_active,description",
        "hostel_maintenance,Hostel Maintenance,drinking_water,Drinking Water & Coolers,"
        "dept_hostel,,warden_b,10,true,false,false,false,true,3,true,"
        "Drinking water and hostel plumbing",
        "sanitation,Sanitation & Cleanliness,campus_waste,Garbage & Cleanliness,"
        "dept_sanitation,,sanitation_lead,10,true,false,false,false,true,2,true,"
        "Campus cleanliness and waste management",
        "campus_safety,Campus Safety & Conduct,harassment_report,Harassment & Ragging,"
        "dept_icc,,icc_chair_hidden,1,true,true,true,true,false,1,true,"
        "Confidential sensitive harassment or safety grievance",
    ]
)


def _migrate_head(pg_uri: str) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", pg_uri)
    command.upgrade(cfg, "head")


@pytest.fixture(scope="module")
def pg_phase5_uri(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """Isolated migrated local PostgreSQL cluster for Phase 5 integration tests."""
    data_dir = tmp_path_factory.mktemp("pg_phase5")
    server = get_server(str(data_dir))
    uri = server.get_uri()
    _migrate_head(uri)
    try:
        yield uri
    finally:
        server.cleanup()


@pytest.fixture
async def pg_phase5_settings(pg_phase5_uri: str) -> AsyncIterator[Settings]:
    """Isolated PostgreSQL settings; resets mutable tables cleanly per test."""
    settings = Settings.for_testing(
        database_url=pg_phase5_uri,
        persistence_backend="postgres",
        database_pool_size=5,
        database_max_overflow=5,
        ai_provider="mock",
        ai_triage_enabled=True,
        ai_max_retries=2,
        ai_max_clarifications=2,
        observability_enabled=True,
    )
    yield settings
    dsn, args = build_asyncpg_engine_config(pg_phase5_uri)
    engine = create_async_engine(dsn, connect_args=args)
    try:
        async with engine.begin() as conn:
            from tests.integration.pg_reset import reset_tables_for_test

            await reset_tables_for_test(
                conn,
                "TRUNCATE TABLE policy_decisions, category_department_mappings, "
                "grievance_categories, departments, complaints, conversation_sessions, "
                "audit_logs CASCADE",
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
            "officer-tok": ActorContext(actor_id="off-1", role=Role.OFFICER),
            "admin-tok": ActorContext(actor_id="adm-1", role=Role.ADMIN),
            "ai-tok": ActorContext(actor_id="ai-service-acct", role=Role.AI_SYSTEM),
        }
    )


def _seed_master_data(client: TestClient) -> None:
    res = client.post(
        "/api/v1/admin/master-data/import",
        headers={"Authorization": "Bearer admin-tok"},
        json={
            "departments_csv": PHASE5_DEPTS_CSV,
            "categories_csv": PHASE5_CATS_CSV,
            "source_version": "v5-test",
        },
    )
    assert res.status_code == 200, res.text


async def test_phase5_ai_triage_http_rbac_safety_and_audit_postgres(
    pg_phase5_settings: Settings,
    pg_phase5_uri: str,
) -> None:
    """Verify POST /api/v1/ai/triage RBAC, zero auto-submit, sensitive policy, and audits."""
    container = build_default_container(pg_phase5_settings)
    object.__setattr__(container, "auth_verifier", _make_verifier())
    app = create_app(settings=pg_phase5_settings, container=container)

    with TestClient(app) as client:
        _seed_master_data(client)

        # 1. Fail-closed unauthenticated access
        unauth = client.post("/api/v1/ai/triage", json={"message": "Water cooler broken"})
        assert unauth.status_code == 401

        # 2. Student runs AI triage on sensitive complaint -> no complaint auto-created
        harassment_msg = "I faced harassment near block B yesterday"
        resp = client.post(
            "/api/v1/ai/triage",
            headers={"Authorization": "Bearer student-tok"},
            json={"message": harassment_msg},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["complaint_created"] is False
        assert data["suggested_category_code"] == "campus_safety"
        assert data["policy_decision"]["sensitive"] is True
        assert data["policy_decision"]["requires_human_review"] is True
        assert data["policy_decision"]["identity_hiding_required"] is True
        assert data["policy_decision"]["auto_resolution_allowed"] is False
        assert "You are a classification component" not in resp.text

        # Confirm zero rows in complaints table & valid AI_SYSTEM audit in audit_logs
        dsn, args = build_asyncpg_engine_config(pg_phase5_uri)
        engine = create_async_engine(dsn, connect_args=args)
        try:
            async with engine.connect() as conn:
                complaint_count = await conn.scalar(text("SELECT COUNT(*) FROM complaints"))
                assert complaint_count == 0
                audit_rows = (
                    await conn.execute(
                        text(
                            "SELECT actor_type, actor_id, action, metadata "
                            "FROM audit_logs WHERE actor_type = 'ai_system'"
                        )
                    )
                ).fetchall()
                assert len(audit_rows) >= 1
                ai_audit = audit_rows[-1]
                assert ai_audit.action == "ai_triage_executed"
                assert "stu-1001" not in str(ai_audit.metadata)
                assert harassment_msg not in str(ai_audit.metadata)

                trace_statuses = (
                    await conn.execute(
                        text("SELECT status FROM ai_execution_traces WHERE execution_id = :id"),
                        {"id": data["execution_id"]},
                    )
                ).scalars()
                assert len(statuses := list(trace_statuses)) >= 5
                assert set(statuses) == {"completed"}
        finally:
            await engine.dispose()

        # 3. Unknown extra request key is strictly rejected (422)
        bad_req = client.post(
            "/api/v1/ai/triage",
            headers={"Authorization": "Bearer student-tok"},
            json={"message": "Water cooler broken", "override_policy": True},
        )
        assert bad_req.status_code == 422

        # 4. Disabled AI triage returns structured manual-fallback response safely
        disabled_settings = pg_phase5_settings.model_copy(update={"ai_triage_enabled": False})
        disabled_container = build_default_container(disabled_settings)
        object.__setattr__(disabled_container, "auth_verifier", _make_verifier())
        disabled_app = create_app(settings=disabled_settings, container=disabled_container)
        with TestClient(disabled_app) as disabled_client:
            disabled_resp = disabled_client.post(
                "/api/v1/ai/triage",
                headers={"Authorization": "Bearer ai-tok"},
                json={"message": "Water cooler broken in hostel"},
            )
            assert disabled_resp.status_code == 200
            d_json = disabled_resp.json()
            assert d_json["status"] == "disabled"
            assert d_json["fallback_to_manual"] is True
            assert d_json["recommended_next_step"] == "manual_intake"
            assert d_json["complaint_created"] is False

        # 5. Policy engine unavailable (deactivate active policy version -> fail closed 503)
        dsn2, args2 = build_asyncpg_engine_config(pg_phase5_uri)
        engine2 = create_async_engine(dsn2, connect_args=args2)
        try:
            async with engine2.begin() as conn:
                await conn.execute(text("UPDATE policy_versions SET is_active = false"))
        finally:
            await engine2.dispose()

        fail_closed = client.post(
            "/api/v1/ai/triage",
            headers={"Authorization": "Bearer officer-tok"},
            json={"message": "Drinking water cooler in hostel building B broken for four days."},
        )
        assert fail_closed.status_code == 503


async def test_phase5_telegram_demo_scenarios_end_to_end_postgres(
    pg_phase5_settings: Settings,
    pg_phase5_uri: str,
) -> None:
    """Execute all 4 required demo scenarios via Telegram -> LangGraph -> Policy -> PostgreSQL."""
    container = build_default_container(pg_phase5_settings)
    object.__setattr__(container, "auth_verifier", _make_verifier())
    app = create_app(settings=pg_phase5_settings, container=container)

    with TestClient(app) as client:
        _seed_master_data(client)

    # Fresh container bound to same migrated DB to exercise full async Telegram handler
    container2 = build_default_container(pg_phase5_settings)
    handler = container2.telegram_handler
    store = container2.conversation_store

    try:
        # --- Scenario 1: English Grievance -> AI Summary + Review + Confirm ---
        u1 = "tg:demo1"
        r1 = await handler.handle_event(
            IncomingTelegramEvent(
                user_key=u1,
                chat_id="c1",
                event_type=IncomingTelegramEventType.COMMAND,
                command="triage",
                command_args=(
                    "Drinking water cooler in hostel building B has been broken for four days."
                ),
            )
        )
        assert "Please review your grievance before submission" in r1[0].text
        assert "Hostel Maintenance" in r1[0].text
        assert "hostel building b" in r1[0].text.lower()
        assert "AI Summary:" in r1[0].text

        # Confirm submits HF- complaint
        c1 = await handler.handle_event(
            IncomingTelegramEvent(
                user_key=u1,
                chat_id="c1",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="action:confirm",
            )
        )
        assert "HF-" in c1[0].text
        assert "Grievance submitted successfully" in c1[0].text

        # --- Scenario 2: Marathi Grievance -> Marathi Review -> Edit Urgency -> Cancel -> Retry ---
        u2 = "tg:demo2"
        await handler.handle_event(
            IncomingTelegramEvent(
                user_key=u2,
                chat_id="c2",
                event_type=IncomingTelegramEventType.COMMAND,
                command="triage",
            )
        )
        r2 = await handler.handle_event(
            IncomingTelegramEvent(
                user_key=u2,
                chat_id="c2",
                event_type=IncomingTelegramEventType.TEXT,
                text="कॉलेजच्या ग्रंथालयाजवळ कचरा साचला आहे आणि दुर्गंधी येत आहे.",
            )
        )
        assert "मराठी" in r2[0].text
        assert "सबमिट करण्यापूर्वी कृपया तुमच्या तक्रारीची पडताळणी करा" in r2[0].text
        assert "Sanitation" in r2[0].text

        # Edit urgency in review card then cancel safely (zero complaint created)
        await handler.handle_event(
            IncomingTelegramEvent(
                user_key=u2,
                chat_id="c2",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="action:edit",
            )
        )
        await handler.handle_event(
            IncomingTelegramEvent(
                user_key=u2,
                chat_id="c2",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="edit:urgency",
            )
        )
        r2_urg = await handler.handle_event(
            IncomingTelegramEvent(
                user_key=u2,
                chat_id="c2",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="urg:urgent",
            )
        )
        assert "तातडी" in r2_urg[0].text
        cancel_mr = await handler.handle_event(
            IncomingTelegramEvent(
                user_key=u2,
                chat_id="c2",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="action:cancel",
            )
        )
        assert "रद्द केले आहे" in cancel_mr[0].text

        # --- Scenario 3: Incomplete Hostel Grievance -> CLARIFICATION persisted in DB ---
        u3 = "tg:demo3"
        r3_init = await handler.handle_event(
            IncomingTelegramEvent(
                user_key=u3,
                chat_id="c3",
                event_type=IncomingTelegramEventType.COMMAND,
                command="triage",
                command_args="Water problem in hostel.",
            )
        )
        assert "clarify" in r3_init[0].text.lower() or "location" in r3_init[0].text.lower()
        sess3 = await store.get(u3)
        assert sess3 is not None
        assert sess3.state == ConversationState.CLARIFICATION
        assert sess3.original_message == "Water problem in hostel."
        assert sess3.clarification_count == 1

        # Verify DB check constraint row in conversation_sessions
        dsn, args = build_asyncpg_engine_config(pg_phase5_uri)
        engine = create_async_engine(dsn, connect_args=args)
        try:
            async with engine.connect() as conn:
                db_state = await conn.scalar(
                    text(
                        "SELECT current_state FROM conversation_sessions "
                        "WHERE channel_user_key = :k"
                    ),
                    {"k": u3},
                )
                assert db_state == "clarification"
        finally:
            await engine.dispose()

        # Student replies to clarification
        r3_fin = await handler.handle_event(
            IncomingTelegramEvent(
                user_key=u3,
                chat_id="c3",
                event_type=IncomingTelegramEventType.TEXT,
                text="Hostel Block B, ground floor washroom tap leaking since 3 days",
            )
        )
        assert "Please review your grievance before submission" in r3_fin[0].text
        assert "Hostel Block B" in r3_fin[0].text
        assert "Original Message:" in r3_fin[0].text
        assert "Water problem in hostel." in r3_fin[0].text

        # Confirm twice -> idempotent submission
        c3_first = await handler.handle_event(
            IncomingTelegramEvent(
                user_key=u3,
                chat_id="c3",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="action:confirm",
            )
        )
        assert "HF-" in c3_first[0].text
        c3_dup = await handler.handle_event(
            IncomingTelegramEvent(
                user_key=u3,
                chat_id="c3",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="action:confirm",
            )
        )
        assert "already submitted" in c3_dup[0].text.lower()

        # --- Scenario 4: Sensitive Case -> Policy Review & Identity Protection -> Confirm ---
        u4 = "tg:demo4"
        r4 = await handler.handle_event(
            IncomingTelegramEvent(
                user_key=u4,
                chat_id="c4",
                event_type=IncomingTelegramEventType.COMMAND,
                command="triage",
                command_args="I faced harassment near block B yesterday",
            )
        )
        assert "human review" in r4[0].text.lower()
        assert "confidentiality" in r4[0].text.lower()
        c4 = await handler.handle_event(
            IncomingTelegramEvent(
                user_key=u4,
                chat_id="c4",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="action:confirm",
            )
        )
        assert "HF-" in c4[0].text

        # --- Hindi Multilingual /triage -> Confirm ---
        u_hi = "tg:demo_hi"
        r_hi = await handler.handle_event(
            IncomingTelegramEvent(
                user_key=u_hi,
                chat_id="c_hi",
                event_type=IncomingTelegramEventType.COMMAND,
                command="triage",
                command_args="मेरे छात्रावास में 3 दिनों से पानी की समस्या है कृपया सहायता करें।",
            )
        )
        assert "सबमिट करने से पहले कृपया अपनी शिकायत की समीक्षा करें" in r_hi[0].text
        c_hi = await handler.handle_event(
            IncomingTelegramEvent(
                user_key=u_hi,
                chat_id="c_hi",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="action:confirm",
            )
        )
        assert "HF-" in c_hi[0].text

        # Verify persisted PostgreSQL complaint count (Demo1, Hindi, Demo3, Demo4 = 4)
        # and verify correlated ai_decision_id in audit_logs (Demo2 was cancelled)
        dsn_verify, args_verify = build_asyncpg_engine_config(pg_phase5_uri)
        engine_verify = create_async_engine(dsn_verify, connect_args=args_verify)
        try:
            async with engine_verify.connect() as conn:
                total_complaints = await conn.scalar(text("SELECT COUNT(*) FROM complaints"))
                assert total_complaints == 4
                correlated_audits = await conn.scalar(
                    text(
                        "SELECT COUNT(*) FROM audit_logs "
                        "WHERE action = 'complaint_submitted' AND metadata ? 'ai_decision_id'"
                    )
                )
                assert correlated_audits == 4
        finally:
            await engine_verify.dispose()

        # --- Fault Tolerance: Provider Unavailable falls back safely preserving draft ---
        faulty_provider = MockAIModelProvider(failure_mode="unavailable", fail_attempts=10)
        faulty_ai_svc = AITriageService(
            provider=faulty_provider,
            master_repo=container2.master_data_repository,
            legacy_category_repo=container2.category_repository,
            policy_service=container2.policy_service,
            audit_sink=container2.audit_sink,
            clock=container2.clock,
            settings=pg_phase5_settings,
            tracer=container2.observability_tracer,
        )
        object.__setattr__(handler, "_ai_triage_service", faulty_ai_svc)

        u5 = "tg:demo5"
        r5_fallback = await handler.handle_event(
            IncomingTelegramEvent(
                user_key=u5,
                chat_id="c5",
                event_type=IncomingTelegramEventType.COMMAND,
                command="triage",
                command_args="Laboratory equipment fan broken in Lab 2",
            )
        )
        assert "manual selection" in r5_fallback[0].text.lower()
        sess5 = await store.get(u5)
        assert sess5 is not None
        assert sess5.state == ConversationState.CATEGORY
        assert sess5.original_message == "Laboratory equipment fan broken in Lab 2"
        assert sess5.description == "Laboratory equipment fan broken in Lab 2"
    finally:
        await container2.aclose()
