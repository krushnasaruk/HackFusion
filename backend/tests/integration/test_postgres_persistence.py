"""PostgreSQL persistence, idempotency, concurrency, security, and restart tests."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from pgserver.postgres_server import get_server
from pydantic import SecretStr
from sqlalchemy.exc import DBAPIError

from alembic import command
from app.api.container import ServiceContainer, build_default_container
from app.channels.telegram.adapter import TelegramBotAdapter
from app.channels.telegram.conversation import ConversationSession, ConversationState
from app.channels.telegram.handlers import (
    IncomingTelegramEvent,
    IncomingTelegramEventType,
    OutgoingTelegramAction,
)
from app.core.config import Settings
from app.core.errors import AuthorizationError, NotFoundError, ValidationAppError
from app.core.security import ActorContext
from app.database.engine import DatabaseManager
from app.database.tables import audit_logs_table, complaints_table
from app.database.url import build_asyncpg_engine_config
from app.infrastructure.postgres_repositories import (
    PostgreSQLAuditSink,
    PostgreSQLCategoryRepository,
    PostgreSQLComplaintRepository,
    PostgreSQLConversationStore,
)
from app.main import create_app
from app.models.audit import AuditEntry
from app.models.enums import (
    ActorType,
    Channel,
    ComplaintStatus,
    Environment,
    Language,
    Role,
    UrgencyLevel,
)
from app.schemas.complaint import ComplaintCreateRequest
from app.services.complaint_service import ComplaintService
from tests.conftest import FixedClock, StubAuthVerifier
from tests.integration.pg_reset import reset_tables_for_test

pytestmark = pytest.mark.integration

BACKEND_DIR = Path(__file__).resolve().parents[2]


class _RecordingSender:
    def __init__(self) -> None:
        self.sent: list[OutgoingTelegramAction] = []

    async def send_actions(
        self,
        actions: tuple[OutgoingTelegramAction, ...],
        *,
        callback_query_id: str | None = None,
    ) -> None:
        _ = callback_query_id
        self.sent.extend(actions)


def _run_migrations(pg_uri: str) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", pg_uri)
    command.upgrade(cfg, "head")


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """Module-scoped local PostgreSQL server migrated to head."""
    data_dir = tmp_path_factory.mktemp("pg_persistence")
    server = get_server(str(data_dir))
    uri = server.get_uri()
    _run_migrations(uri)
    try:
        yield uri
    finally:
        server.cleanup()


@pytest.fixture
async def pg_settings(pg_uri: str) -> AsyncIterator[Settings]:
    """Provide isolated test Settings targeting the live local PostgreSQL instance."""
    settings = Settings.for_testing(
        database_url=pg_uri,
        persistence_backend="postgres",
        database_pool_size=5,
        database_max_overflow=10,
        database_connect_timeout=5.0,
    )
    yield settings
    # Clean dynamic tables after each test while keeping seeded categories intact.
    from sqlalchemy.ext.asyncio import create_async_engine

    dsn, connect_args = build_asyncpg_engine_config(pg_uri)
    engine = create_async_engine(dsn, connect_args=connect_args)
    try:
        async with engine.begin() as conn:
            await reset_tables_for_test(
                conn,
                "TRUNCATE TABLE complaints, conversation_sessions, audit_logs "
                "RESTART IDENTITY CASCADE",
            )
    finally:
        await engine.dispose()


async def test_postgres_repositories_crud_pagination_status_categories_and_audit(
    pg_settings: Settings,
) -> None:
    db = DatabaseManager(pg_settings)
    db.initialize()
    try:
        cat_repo = PostgreSQLCategoryRepository(db)
        comp_repo = PostgreSQLComplaintRepository(db)
        audit_sink = PostgreSQLAuditSink(db)
        session_store = PostgreSQLConversationStore(db, ttl_seconds=1800)

        categories = await cat_repo.list_categories()
        assert len(categories) == 5
        cat = await cat_repo.get_by_code("facilities_maintenance")
        assert cat is not None
        assert await cat_repo.get_by_code("unknown_code") is None

        base_time = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
        service = ComplaintService(
            repository=comp_repo,
            audit_sink=audit_sink,
            clock=FixedClock(base_time),
            settings=pg_settings,
            category_repository=cat_repo,
            transaction_manager=db,
        )

        created_ids: list[str] = []
        for idx in range(3):
            service._clock = FixedClock(base_time + timedelta(minutes=idx))
            rec = await service.create_complaint(
                ComplaintCreateRequest(
                    originating_channel=Channel.TELEGRAM,
                    channel_user_ref="70001",
                    language=Language.EN,
                    category_code="facilities_maintenance",
                    description=f"Pagination test complaint number {idx + 1}.",
                    location="Building A",
                    urgency=UrgencyLevel.NORMAL,
                    confirmed_by_submitter=True,
                    idempotency_key=f"pg-item-{idx}",
                ),
                request_id=f"req-{idx}",
            )
            created_ids.append(rec.complaint_id)

        # Pagination ordered newest-first
        page1 = await comp_repo.list_by_channel_user(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="70001",
            limit=2,
            offset=0,
        )
        page2 = await comp_repo.list_by_channel_user(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="70001",
            limit=2,
            offset=2,
        )
        assert [item.complaint_id for item in page1] == [created_ids[2], created_ids[1]]
        assert [item.complaint_id for item in page2] == [created_ids[0]]

        # Status update & audit persistence
        updated = await service.update_status(
            complaint_id=created_ids[0],
            new_status=ComplaintStatus.UNDER_REVIEW,
            actor_id="officer_1",
            actor_type=ActorType.USER,
            reason="Assigned for initial inspection.",
        )
        assert updated.status == ComplaintStatus.UNDER_REVIEW

        audits = await audit_sink.list_entries(complaint_id=created_ids[0])
        assert [a.action for a in audits] == ["complaint_submitted", "complaint_status_updated"]

        # AI_SYSTEM audit entry preserves component_id, reason, and confidence
        ai_entry = AuditEntry(
            complaint_id=created_ids[0],
            actor_type=ActorType.AI_SYSTEM,
            actor_id="ai_system",
            action="test_ai_audit_persisted",
            component_id="phase3-audit-check",
            reason="Verifying AI_SYSTEM invariants in Postgres.",
            confidence=0.95,
            timestamp=base_time + timedelta(minutes=5),
            metadata={"description": "should_be_stripped", "email": "secret@uni.edu", "ok": 1},
        )
        await audit_sink.record(ai_entry)
        persisted_audits = await audit_sink.list_entries(complaint_id=created_ids[0])
        assert persisted_audits[-1].component_id == "phase3-audit-check"
        assert persisted_audits[-1].confidence == 0.95
        assert "description" not in persisted_audits[-1].metadata
        assert persisted_audits[-1].metadata["email"] == "[REDACTED]"

        # Session lifecycle: create, update, restore, delete
        session_model = ConversationSession(
            user_key="70001",
            state=ConversationState.LOCATION,
            language=Language.HI,
            description="Water cooler broken",
            category_code="facilities_maintenance",
            category_label="सुविधाएं और रखरखाव",
            submission_idempotency_key="sess-key-1",
            created_at=base_time,
            updated_at=base_time,
        )
        await session_store.save(session_model)
        restored = await session_store.get("70001")
        assert restored == session_model
        await session_store.delete("70001")
        assert await session_store.get("70001") is None

        # Missing complaint update raises NotFoundError
        with pytest.raises(NotFoundError):
            await comp_repo.update_status(
                complaint_id="HF-2026-23456789",
                new_status=ComplaintStatus.RESOLVED,
                updated_at=base_time,
            )
    finally:
        await db.dispose()


async def test_postgres_enforces_db_constraints_and_audit_immutability(
    pg_settings: Settings,
) -> None:
    db = DatabaseManager(pg_settings)
    db.initialize()
    try:
        audit_sink = PostgreSQLAuditSink(db)
        now = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
        await audit_sink.record(
            AuditEntry(
                actor_type=ActorType.SYSTEM,
                actor_id="system",
                action="boot",
                timestamp=now,
            )
        )

        # Direct SQL UPDATE and DELETE on audit_logs must be blocked by DB trigger.
        async with db.session_scope() as (session, _):
            with pytest.raises(DBAPIError, match="immutable"):
                await session.execute(audit_logs_table.update().values(action="tampered"))
        async with db.session_scope() as (session, _):
            with pytest.raises(DBAPIError, match="immutable"):
                await session.execute(audit_logs_table.delete())

        # Direct SQL insert violating confirmed_by_submitter=True must fail DB check constraint.
        async with db.session_scope() as (session, _):
            with pytest.raises(DBAPIError, match="ck_complaints_confirmed_true"):
                await session.execute(
                    complaints_table.insert().values(
                        complaint_id="HF-2026-99999999",
                        channel="telegram",
                        channel_user_key="123",
                        channel_identity_verified=False,
                        language="en",
                        category_code="other_general",
                        category_label="Other / General",
                        description="Unconfirmed direct SQL attempt",
                        location="Library",
                        urgency="low",
                        status="awaiting_review",
                        confirmed_by_submitter=False,
                        submission_idempotency_key=None,
                        created_at=now,
                        updated_at=now,
                    )
                )
    finally:
        await db.dispose()


async def test_concurrent_idempotency_separate_submissions_and_failed_tx_rollback(
    pg_settings: Settings,
) -> None:
    db = DatabaseManager(pg_settings)
    db.initialize()
    try:
        comp_repo = PostgreSQLComplaintRepository(db)
        cat_repo = PostgreSQLCategoryRepository(db)
        audit_sink = PostgreSQLAuditSink(db)
        service = ComplaintService(
            repository=comp_repo,
            audit_sink=audit_sink,
            clock=FixedClock(),
            settings=pg_settings,
            category_repository=cat_repo,
            transaction_manager=db,
        )

        # 1. Ten concurrent submissions with identical idempotency_key create exactly ONE row.
        same_req = ComplaintCreateRequest(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="80001",
            language=Language.EN,
            category_code="academic_support",
            description="Concurrent double-tap test description.",
            location="Block B",
            urgency=UrgencyLevel.HIGH,
            confirmed_by_submitter=True,
            idempotency_key="concurrent-idem-key",
        )
        results = await asyncio.gather(*(service.create_complaint(same_req) for _ in range(10)))
        unique_ids = {item.complaint_id for item in results}
        assert len(unique_ids) == 1
        persisted = await comp_repo.list_by_channel_user(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="80001",
        )
        assert len(persisted) == 1
        assert len(await audit_sink.list_entries(complaint_id=persisted[0].complaint_id)) == 1

        # 2. Separate submissions with identical description but distinct keys create separate rows.
        req_a = same_req.model_copy(update={"idempotency_key": "separate-key-a"})
        req_b = same_req.model_copy(update={"idempotency_key": "separate-key-b"})
        rec_a = await service.create_complaint(req_a)
        rec_b = await service.create_complaint(req_b)
        assert rec_a.complaint_id != rec_b.complaint_id

        # 3. Failed audit step inside transaction rolls back complaint insert cleanly.
        class _FailingAuditSink:
            async def record(self, entry: AuditEntry) -> None:
                _ = entry
                raise ValidationAppError("Simulated audit write failure", code="audit_failed")

            async def list_entries(
                self, *, complaint_id: str | None = None
            ) -> tuple[AuditEntry, ...]:
                _ = complaint_id
                return ()

        failing_service = ComplaintService(
            repository=comp_repo,
            audit_sink=_FailingAuditSink(),
            clock=FixedClock(),
            settings=pg_settings,
            category_repository=cat_repo,
            transaction_manager=db,
        )
        with pytest.raises(ValidationAppError, match="Simulated audit write failure"):
            await failing_service.create_complaint(
                same_req.model_copy(update={"idempotency_key": "rollback-test-key"})
            )

        assert (
            await comp_repo.get_by_idempotency_key(
                originating_channel=Channel.TELEGRAM,
                channel_user_ref="80001",
                idempotency_key="rollback-test-key",
            )
            is None
        )
    finally:
        await db.dispose()


async def test_persistence_survives_app_restart_and_postgres_process_restart(
    tmp_path: Path,
) -> None:
    """Verify full durability across FastAPI app reinitialization AND PostgreSQL process restart."""
    pg_data_dir = tmp_path / "restart_pgdata"
    server_one = get_server(str(pg_data_dir))
    uri_one = server_one.get_uri()
    await asyncio.to_thread(_run_migrations, uri_one)

    verifier = StubAuthVerifier({"stu-1": ActorContext(actor_id="stu-1", role=Role.STUDENT)})
    settings_one = Settings.for_testing(database_url=uri_one, persistence_backend="postgres")
    container_one = build_default_container(settings_one)
    object.__setattr__(container_one, "auth_verifier", verifier)
    app_one = create_app(settings=settings_one, container=container_one)

    with TestClient(app_one) as client_one:
        ready_res = client_one.get("/api/v1/health/ready")
        assert ready_res.status_code == 200
        create_res = client_one.post(
            "/api/v1/complaints",
            headers={"Authorization": "Bearer stu-1"},
            json={
                "originating_channel": "web",
                "channel_user_ref": "stu-1",
                "language": "en",
                "category_code": "hostel_dining",
                "description": "Hostel dining water filter needs replacement urgently.",
                "location": "Hostel Mess Hall",
                "urgency": "high",
                "confirmed_by_submitter": True,
                "idempotency_key": "restart-check-1",
            },
        )
        assert create_res.status_code == 201
        complaint_id = create_res.json()["complaint_id"]

    # Shut down the PostgreSQL server completely, then start a brand-new server on same data dir.
    server_one.cleanup()

    server_two = get_server(str(pg_data_dir))
    try:
        uri_two = server_two.get_uri()
        settings_two = Settings.for_testing(database_url=uri_two, persistence_backend="postgres")
        container_two = build_default_container(settings_two)
        object.__setattr__(container_two, "auth_verifier", verifier)
        app_two = create_app(settings=settings_two, container=container_two)

        with TestClient(app_two) as client_two:
            get_res = client_two.get(
                f"/api/v1/complaints/{complaint_id}?originating_channel=web",
                headers={"Authorization": "Bearer stu-1"},
            )
        assert get_res.status_code == 200
        assert get_res.json()["complaint_id"] == complaint_id
        assert get_res.json()["status"] == "awaiting_review"
    finally:
        server_two.cleanup()


async def test_telegram_full_marathi_flow_and_incomplete_session_survive_restart(
    pg_settings: Settings,
) -> None:
    """Verify full Marathi Telegram intake and mid-draft restart recovery with PostgreSQL."""
    # Instance 1: Start incomplete Marathi draft and stop at LOCATION.
    c1: ServiceContainer = build_default_container(pg_settings)
    s1 = _RecordingSender()
    a1 = TelegramBotAdapter(handler=c1.telegram_handler, reply_sender=s1)
    uid = 90123456

    try:
        await a1.process_raw_payload(
            {
                "update_id": 1,
                "message": {
                    "message_id": 1,
                    "date": 1796299200,
                    "chat": {"id": uid, "type": "private"},
                    "from": {"id": uid, "is_bot": False, "first_name": "Test"},
                    "text": "/start",
                },
            },
            deliver_replies=True,
        )
        await a1.process_raw_payload(
            {
                "update_id": 2,
                "callback_query": {
                    "id": "cb-2",
                    "from": {"id": uid, "is_bot": False, "first_name": "Test"},
                    "message": {
                        "message_id": 1,
                        "date": 1796299200,
                        "chat": {"id": uid, "type": "private"},
                        "text": "p",
                    },
                    "chat_instance": "i1",
                    "data": "lang:mr",
                },
            },
            deliver_replies=True,
        )
        await a1.process_raw_payload(
            {
                "update_id": 3,
                "message": {
                    "message_id": 3,
                    "date": 1796299200,
                    "chat": {"id": uid, "type": "private"},
                    "from": {"id": uid, "is_bot": False, "first_name": "Test"},
                    "text": "प्रयोगशाळेतील वीज पुरवठा वारंवार खंडित होत आहे.",
                },
            },
            deliver_replies=True,
        )
        await a1.process_raw_payload(
            {
                "update_id": 4,
                "callback_query": {
                    "id": "cb-4",
                    "from": {"id": uid, "is_bot": False, "first_name": "Test"},
                    "message": {
                        "message_id": 3,
                        "date": 1796299200,
                        "chat": {"id": uid, "type": "private"},
                        "text": "p",
                    },
                    "chat_instance": "i1",
                    "data": "cat:facilities_maintenance",
                },
            },
            deliver_replies=True,
        )
    finally:
        await c1.aclose()

    # Instance 2: Brand-new container resumes from persisted LOCATION state without /start!
    c2: ServiceContainer = build_default_container(pg_settings)
    s2 = _RecordingSender()
    a2 = TelegramBotAdapter(handler=c2.telegram_handler, reply_sender=s2)
    try:
        # Another user cannot read or hijack uid's session
        assert await c2.conversation_store.get("99999999") is None

        await a2.process_raw_payload(
            {
                "update_id": 5,
                "message": {
                    "message_id": 5,
                    "date": 1796299200,
                    "chat": {"id": uid, "type": "private"},
                    "from": {"id": uid, "is_bot": False, "first_name": "Test"},
                    "text": "Block B, Laboratory 2",
                },
            },
            deliver_replies=True,
        )
        await a2.process_raw_payload(
            {
                "update_id": 6,
                "callback_query": {
                    "id": "cb-6",
                    "from": {"id": uid, "is_bot": False, "first_name": "Test"},
                    "message": {
                        "message_id": 5,
                        "date": 1796299200,
                        "chat": {"id": uid, "type": "private"},
                        "text": "p",
                    },
                    "chat_instance": "i1",
                    "data": "urg:high",
                },
            },
            deliver_replies=True,
        )
        await a2.process_raw_payload(
            {
                "update_id": 7,
                "callback_query": {
                    "id": "cb-7",
                    "from": {"id": uid, "is_bot": False, "first_name": "Test"},
                    "message": {
                        "message_id": 6,
                        "date": 1796299200,
                        "chat": {"id": uid, "type": "private"},
                        "text": "p",
                    },
                    "chat_instance": "i1",
                    "data": "action:confirm",
                },
            },
            deliver_replies=True,
        )
        match = re.search(r"HF-\d{4}-[23456789ABCDEFGHJKMNPQRSTUVWXYZ]{8}", s2.sent[-1].text)
        assert match is not None
        complaint_id = match.group(0)
    finally:
        await c2.aclose()

    # Instance 3: Restart again and verify /status & cross-user security against PostgreSQL.
    c3: ServiceContainer = build_default_container(pg_settings)
    s3 = _RecordingSender()
    a3 = TelegramBotAdapter(handler=c3.telegram_handler, reply_sender=s3)
    try:
        await a3.process_raw_payload(
            {
                "update_id": 8,
                "message": {
                    "message_id": 8,
                    "date": 1796299200,
                    "chat": {"id": uid, "type": "private"},
                    "from": {"id": uid, "is_bot": False, "first_name": "Test"},
                    "text": f"/status {complaint_id}",
                },
            },
            deliver_replies=True,
        )
        assert complaint_id in s3.sent[-1].text

        # Cross-user denial
        with pytest.raises(AuthorizationError):
            await c3.complaint_service.get_status_for_channel_user(
                complaint_id=complaint_id,
                originating_channel=Channel.TELEGRAM,
                channel_user_ref="77777777",
            )

        record = await c3.complaint_service.get_status_for_channel_user(
            complaint_id=complaint_id,
            originating_channel=Channel.TELEGRAM,
            channel_user_ref=str(uid),
        )
        assert record.channel_identity_verified is False
        assert record.language == Language.MR
    finally:
        await c3.aclose()


async def test_postgres_outage_fails_safely_without_leaking_credentials(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """When PostgreSQL is unreachable, readiness and writes fail closed with 503 safely."""
    secret_dsn = "postgresql+asyncpg://postgres:hidden_db_pw@127.0.0.1:59999/hackfusion"
    settings = Settings(
        _env_file=None,
        environment=Environment.PRODUCTION,
        debug=False,
        cors_allowed_origins=["https://portal.example.edu"],
        database_url=SecretStr(secret_dsn),
        database_ssl_mode="require",
        database_connect_timeout=1.0,
    )
    verifier = StubAuthVerifier({"stu-1": ActorContext(actor_id="stu-1", role=Role.STUDENT)})
    container = build_default_container(settings)
    object.__setattr__(container, "auth_verifier", verifier)
    app = create_app(settings=settings, container=container)

    with caplog.at_level("DEBUG", logger="hackfusion"), TestClient(app) as client:
        live = client.get("/health")
        ready = client.get("/api/v1/health/ready")
        post_res = client.post(
            "/api/v1/complaints",
            headers={"Authorization": "Bearer stu-1"},
            json={
                "originating_channel": "web",
                "channel_user_ref": "stu-1",
                "language": "en",
                "category_code": "other_general",
                "description": "Outage test complaint must not succeed.",
                "location": "Library",
                "urgency": "low",
                "confirmed_by_submitter": True,
            },
        )

    assert live.status_code == 200
    assert ready.status_code == 503
    assert ready.json()["code"] == "service_unavailable"
    assert post_res.status_code == 503
    assert post_res.json()["code"] == "database_unavailable"
    assert "hidden_db_pw" not in ready.text
    assert "hidden_db_pw" not in post_res.text
    assert "59999" not in post_res.text
    assert "SELECT" not in post_res.text
    assert "hidden_db_pw" not in caplog.text

    # Telegram handler also degrades safely without exposing internal DB errors.
    tg_actions = await container.telegram_handler.handle_event(
        IncomingTelegramEvent(
            user_key="12345",
            chat_id="12345",
            event_type=IncomingTelegramEventType.COMMAND,
            command="start",
        )
    )
    assert len(tg_actions) == 1
    assert "59999" not in tg_actions[0].text
    assert "hidden_db_pw" not in tg_actions[0].text
    assert "unexpected error" in tg_actions[0].text.lower()
    await container.aclose()


async def test_postgres_session_expiry_cancellation_and_concurrent_confirm_protection(
    pg_settings: Settings,
) -> None:
    """Verify cancelled/expired sessions do not submit and confirm double-taps deduplicate."""
    db = DatabaseManager(pg_settings)
    db.initialize()
    try:
        cat_repo = PostgreSQLCategoryRepository(db)
        comp_repo = PostgreSQLComplaintRepository(db)
        audit_sink = PostgreSQLAuditSink(db)
        store = PostgreSQLConversationStore(db, ttl_seconds=60)
        clock_time = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)

        class _MutableClock:
            def __init__(self, initial: datetime) -> None:
                self.now = initial

            def now_utc(self) -> datetime:
                return self.now

        clock = _MutableClock(clock_time)
        service = ComplaintService(
            repository=comp_repo,
            audit_sink=audit_sink,
            clock=clock,
            settings=pg_settings,
            category_repository=cat_repo,
            transaction_manager=db,
        )
        from app.channels.telegram.handlers import TelegramUpdateHandler

        handler = TelegramUpdateHandler(
            complaint_service=service,
            conversation_store=store,
            clock=clock,
            settings=pg_settings.model_copy(update={"telegram_conversation_ttl_seconds": 60}),
        )

        # 1. Cancelled session cannot create a complaint even if confirm callback arrives.
        await handler.handle_event(
            IncomingTelegramEvent(
                user_key="6001",
                chat_id="6001",
                event_type=IncomingTelegramEventType.COMMAND,
                command="start",
            )
        )
        await handler.handle_event(
            IncomingTelegramEvent(
                user_key="6001",
                chat_id="6001",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="lang:en",
            )
        )
        await handler.handle_event(
            IncomingTelegramEvent(
                user_key="6001",
                chat_id="6001",
                event_type=IncomingTelegramEventType.COMMAND,
                command="cancel",
            )
        )
        stale_confirm = await handler.handle_event(
            IncomingTelegramEvent(
                user_key="6001",
                chat_id="6001",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="action:confirm",
            )
        )
        assert "/start" in stale_confirm[0].text
        assert (
            await comp_repo.list_by_channel_user(
                originating_channel=Channel.TELEGRAM,
                channel_user_ref="6001",
            )
            == ()
        )

        # 2. Expired session cannot create a complaint on stale Confirm callback.
        await handler.handle_event(
            IncomingTelegramEvent(
                user_key="6002",
                chat_id="6002",
                event_type=IncomingTelegramEventType.COMMAND,
                command="start",
            )
        )
        await handler.handle_event(
            IncomingTelegramEvent(
                user_key="6002",
                chat_id="6002",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="lang:en",
            )
        )
        await handler.handle_event(
            IncomingTelegramEvent(
                user_key="6002",
                chat_id="6002",
                event_type=IncomingTelegramEventType.TEXT,
                text="Laboratory ventilation fan stopped working today.",
            )
        )
        await handler.handle_event(
            IncomingTelegramEvent(
                user_key="6002",
                chat_id="6002",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="cat:facilities_maintenance",
            )
        )
        await handler.handle_event(
            IncomingTelegramEvent(
                user_key="6002",
                chat_id="6002",
                event_type=IncomingTelegramEventType.TEXT,
                text="Laboratory 1",
            )
        )
        await handler.handle_event(
            IncomingTelegramEvent(
                user_key="6002",
                chat_id="6002",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="urg:normal",
            )
        )
        clock.now = clock.now + timedelta(seconds=120)
        expired_res = await handler.handle_event(
            IncomingTelegramEvent(
                user_key="6002",
                chat_id="6002",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="action:confirm",
            )
        )
        assert "expired" in expired_res[0].text.lower()
        assert (
            await comp_repo.list_by_channel_user(
                originating_channel=Channel.TELEGRAM,
                channel_user_ref="6002",
            )
            == ()
        )

        # 3. Concurrent double-tap Confirm via PostgreSQL advisory lock creates only ONE complaint.
        await handler.handle_event(
            IncomingTelegramEvent(
                user_key="6003",
                chat_id="6003",
                event_type=IncomingTelegramEventType.COMMAND,
                command="start",
            )
        )
        await handler.handle_event(
            IncomingTelegramEvent(
                user_key="6003",
                chat_id="6003",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="lang:en",
            )
        )
        await handler.handle_event(
            IncomingTelegramEvent(
                user_key="6003",
                chat_id="6003",
                event_type=IncomingTelegramEventType.TEXT,
                text="Concurrent Telegram double-tap confirmation test.",
            )
        )
        await handler.handle_event(
            IncomingTelegramEvent(
                user_key="6003",
                chat_id="6003",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="cat:other_general",
            )
        )
        await handler.handle_event(
            IncomingTelegramEvent(
                user_key="6003",
                chat_id="6003",
                event_type=IncomingTelegramEventType.TEXT,
                text="Building A",
            )
        )
        await handler.handle_event(
            IncomingTelegramEvent(
                user_key="6003",
                chat_id="6003",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="urg:urgent",
            )
        )

        confirm_event = IncomingTelegramEvent(
            user_key="6003",
            chat_id="6003",
            event_type=IncomingTelegramEventType.CALLBACK,
            callback_data="action:confirm",
        )
        await asyncio.gather(*(handler.handle_event(confirm_event) for _ in range(5)))
        saved = await comp_repo.list_by_channel_user(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="6003",
        )
        assert len(saved) == 1
    finally:
        await db.dispose()
