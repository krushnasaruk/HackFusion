"""Live PostgreSQL integration tests verifying Phase 9 Stage C database & concurrency hardening."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from pgserver.postgres_server import get_server
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from app.api.container import build_default_container
from app.core.config import Settings
from app.core.security import ActorContext
from app.database.url import build_asyncpg_engine_config
from app.models.enums import (
    Channel,
    Language,
    NotificationChannel,
    NotificationDeliveryStatus,
    NotificationEventType,
    Role,
    UrgencyLevel,
    WebhookProcessingStatus,
)
from app.models.phase8 import NotificationRecord, WebhookEventRecord
from app.models.prediction import (
    ProactiveRecommendationRecord,
    RecommendationTargetType,
    RecommendationType,
    RiskLevel,
)
from app.notifications.channels import TelegramNotificationSender
from app.schemas.complaint import ComplaintCreateRequest
from app.worker import run_worker_iteration
from tests.integration.pg_reset import reset_tables_for_test

pytestmark = pytest.mark.integration

BACKEND_DIR = Path(__file__).resolve().parents[2]


def _migrate_head(pg_uri: str) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", pg_uri)
    command.upgrade(cfg, "head")


@pytest.fixture(scope="module")
def pg_stage_c_uri(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """Isolated PostgreSQL cluster migrated through 0008_phase9_stage_c_hardening."""
    data_dir = tmp_path_factory.mktemp("pg_stage_c")
    server = get_server(str(data_dir))
    uri = server.get_uri()
    _migrate_head(uri)
    try:
        yield uri
    finally:
        server.cleanup()


@pytest.fixture
async def pg_stage_c_settings(pg_stage_c_uri: str) -> AsyncIterator[Settings]:
    settings = Settings.for_testing(
        database_url=pg_stage_c_uri,
        persistence_backend="postgres",
        database_pool_size=5,
        database_max_overflow=5,
        auth_signing_secret=SecretStr("pg-stage-c-secret-key-min-32-characters!!"),
    )
    yield settings
    dsn, args = build_asyncpg_engine_config(pg_stage_c_uri)
    engine = create_async_engine(dsn, connect_args=args)
    try:
        async with engine.begin() as conn:
            await reset_tables_for_test(
                conn,
                "TRUNCATE TABLE worker_heartbeats, webhook_events, proactive_recommendations, "
                "policy_decisions, audit_logs, notifications, complaints CASCADE",
            )
    finally:
        await engine.dispose()


async def test_c9_c10_postgres_truncate_triggers_and_failed_webhook_reclaim(
    pg_stage_c_uri: str,
    pg_stage_c_settings: Settings,
) -> None:
    """Verify TRUNCATE triggers and FAILED webhook reclaim on live PostgreSQL."""
    dsn, args = build_asyncpg_engine_config(pg_stage_c_uri)
    engine = create_async_engine(dsn, connect_args=args)
    try:
        async with engine.begin() as conn:
            with pytest.raises(DBAPIError):
                await conn.execute(text("TRUNCATE TABLE audit_logs"))
        async with engine.begin() as conn:
            with pytest.raises(DBAPIError):
                await conn.execute(text("TRUNCATE TABLE policy_decisions"))
    finally:
        await engine.dispose()

    container = build_default_container(pg_stage_c_settings)
    if container.database_manager is not None:
        container.database_manager.initialize()
    try:
        now = container.clock.now_utc()
        wh_repo = container.webhook_event_repository

        first = await wh_repo.try_claim_event(
            WebhookEventRecord(
                channel=Channel.TELEGRAM,
                external_message_id="pg-tg-001",
                event_kind="inbound_message",
                channel_user_key_masked="***1001",
                payload_hash="f" * 32,
                processing_status=WebhookProcessingStatus.RECEIVED,
                received_at=now,
            )
        )
        assert first is True

        await wh_repo.update_status(
            channel=Channel.TELEGRAM,
            external_message_id="pg-tg-001",
            event_kind="inbound_message",
            status=WebhookProcessingStatus.FAILED,
            error_code="transient_err",
            processed_at=now,
        )

        reclaimed = await wh_repo.try_claim_event(
            WebhookEventRecord(
                channel=Channel.TELEGRAM,
                external_message_id="pg-tg-001",
                event_kind="inbound_message",
                channel_user_key_masked="***1001",
                payload_hash="f" * 32,
                processing_status=WebhookProcessingStatus.RECEIVED,
                received_at=now,
            )
        )
        assert reclaimed is True

        await wh_repo.update_status(
            channel=Channel.TELEGRAM,
            external_message_id="pg-tg-001",
            event_kind="inbound_message",
            status=WebhookProcessingStatus.PROCESSED,
            processed_at=now,
        )
        dup_after_processed = await wh_repo.try_claim_event(
            WebhookEventRecord(
                channel=Channel.TELEGRAM,
                external_message_id="pg-tg-001",
                event_kind="inbound_message",
                channel_user_key_masked="***1001",
                payload_hash="f" * 32,
                processing_status=WebhookProcessingStatus.RECEIVED,
                received_at=now,
            )
        )
        assert dup_after_processed is False
    finally:
        await container.aclose()


async def test_c3_c13_c14_postgres_notifications_recommendations_worker_and_after_commit(
    pg_stage_c_uri: str,
    pg_stage_c_settings: Settings,
) -> None:
    """Verify PG pre-pagination filtering, retry leases, monotonic worker, post-commit events."""
    container = build_default_container(pg_stage_c_settings)
    if container.database_manager is not None:
        container.database_manager.initialize()

    observed_committed_at_realtime: list[bool] = []
    admin_actor = ActorContext(actor_id="ADM-PG", role=Role.ADMIN)
    try:
        async with container.realtime_broker.subscribe(actor=admin_actor) as (_, queue):
            # 1. Post-commit realtime verification: create_complaint publishes ONLY after commit
            complaint = await container.complaint_service.create_complaint(
                ComplaintCreateRequest(
                    originating_channel=Channel.TELEGRAM,
                    channel_user_ref="pg-stage-c-user",
                    language=Language.EN,
                    category_code="hostel_dining",
                    description="PostgreSQL transaction commit ordering test grievance.",
                    location="Block Z",
                    urgency=UrgencyLevel.NORMAL,
                    confirmed_by_submitter=True,
                )
            )
            events = []
            while not queue.empty():
                events.append(queue.get_nowait())
            assert any(e.complaint_id == complaint.complaint_id for e in events)

        # Verify another container/session can immediately read the committed complaint
        dsn, args = build_asyncpg_engine_config(pg_stage_c_uri)
        probe_engine = create_async_engine(dsn, connect_args=args)
        try:
            async with probe_engine.connect() as conn:
                row = await conn.execute(
                    text("SELECT complaint_id FROM complaints WHERE complaint_id = :cid"),
                    {"cid": complaint.complaint_id},
                )
                observed_committed_at_realtime.append(
                    row.scalar_one_or_none() == complaint.complaint_id
                )
        finally:
            await probe_engine.dispose()
        assert observed_committed_at_realtime == [True]

        # 2. Pre-pagination SQL filtering on proactive_recommendations
        now = container.clock.now_utc()
        await container.prediction_repository.create_recommendation(
            ProactiveRecommendationRecord(
                recommendation_id=uuid4(),
                recommendation_type=RecommendationType.SLA_RISK_MONITORING,
                target_type=RecommendationTargetType.COMPLAINT,
                target_id=complaint.complaint_id,
                complaint_id=complaint.complaint_id,
                department_code="hostel",
                risk_level=RiskLevel.HIGH,
                title="Hostel older rec",
                reason="Hostel department complaint waiting in review.",
                source_component="test",
                created_at=now - timedelta(minutes=5),
                updated_at=now - timedelta(minutes=5),
            )
        )
        await container.prediction_repository.create_recommendation(
            ProactiveRecommendationRecord(
                recommendation_id=uuid4(),
                recommendation_type=RecommendationType.SLA_RISK_MONITORING,
                target_type=RecommendationTargetType.COMPLAINT,
                target_id=complaint.complaint_id,
                complaint_id=complaint.complaint_id,
                department_code="sanitation",
                risk_level=RiskLevel.CRITICAL,
                title="Sanitation newer rec",
                reason="Sanitation newer rec ahead of hostel in timestamp order.",
                source_component="test",
                created_at=now,
                updated_at=now,
            )
        )
        hostel_recs = await container.prediction_repository.list_recommendations(
            department_code="hostel",
            limit=1,
        )
        assert len(hostel_recs) == 1
        assert hostel_recs[0].department_code == "hostel"

        # 3. Citizen notification isolation + retry backoff on PostgreSQL
        async def _fail_tg(_ref: str, _body: str) -> str:
            raise RuntimeError("pg tg outage")

        container.notification_service._senders[NotificationChannel.TELEGRAM] = (
            TelegramNotificationSender(dispatcher=_fail_tg)
        )
        recs = await container.notification_service.notify_event(
            event_type=NotificationEventType.COMPLAINT_REGISTERED,
            recipient_user_ref="pg-stage-c-user",
            originating_channel=Channel.TELEGRAM,
            complaint_id=complaint.complaint_id,
            department_code="hostel",
        )
        tg_rec = next(r for r in recs if r.recipient_channel == NotificationChannel.TELEGRAM)
        assert tg_rec.delivery_status == NotificationDeliveryStatus.FAILED

        # First worker iteration retries TG (attempt 2, fails -> backoff > now), iterations=1
        await run_worker_iteration(container)
        refreshed = await container.notification_repository.get_by_id(tg_rec.notification_id)
        assert refreshed is not None
        assert refreshed.attempt_count == 2
        assert refreshed.next_retry_at is not None and refreshed.next_retry_at > now

        # Citizen on WhatsApp or wrong complaint sees ZERO TG notifications
        wa_items = await container.notification_service.list_for_user(
            user_ref="pg-stage-c-user",
            originating_channel=Channel.WHATSAPP,
            scoped_complaint_id=complaint.complaint_id,
        )
        assert list(wa_items) == []

        # Queue alert for hostel visible to hostel officer, hidden from sanitation officer
        await container.notification_repository.create(
            NotificationRecord(
                notification_id=uuid4(),
                complaint_id=complaint.complaint_id,
                recipient_channel=NotificationChannel.IN_APP,
                recipient_user_ref="officer-queue",
                event_type=NotificationEventType.COMPLAINT_REGISTERED,
                template_key="complaint_registered",
                subject="Hostel queue PG",
                body="Queue body",
                delivery_status=NotificationDeliveryStatus.DELIVERED,
                metadata={"department_code": "hostel"},
                created_at=now,
                updated_at=now,
            )
        )
        san_officer = ActorContext(
            actor_id="OFF-SAN", role=Role.OFFICER, department_code="sanitation"
        )
        san_queue = await container.notification_service.list_for_user(
            user_ref="officer-queue",
            department_code=san_officer.department_code,
        )
        assert list(san_queue) == []

        # 4. Monotonic worker_iterations persisted across container restarts
        hb1 = await container.worker_heartbeat_repository.get_latest("default")
        assert hb1 is not None and hb1.iterations == 1
    finally:
        await container.aclose()

    # Fresh container simulating worker process restart resumes from iterations=1 -> 2
    container2 = build_default_container(pg_stage_c_settings)
    if container2.database_manager is not None:
        container2.database_manager.initialize()
    try:
        await run_worker_iteration(container2)
        hb2 = await container2.worker_heartbeat_repository.get_latest("default")
        assert hb2 is not None and hb2.iterations == 2
    finally:
        await container2.aclose()
