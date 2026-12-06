"""Live PostgreSQL integration tests verifying Phase 9 Stage B Task 1 and Task 2."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from alembic.config import Config
from pgserver.postgres_server import get_server
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from app.api.container import build_default_container
from app.core.config import Settings
from app.core.security import hash_verification_challenge
from app.database.url import build_asyncpg_engine_config
from app.main import create_app
from app.models.enums import Channel, ComplaintStatus, Language, UrgencyLevel
from app.models.phase8 import CitizenChallengeRecord
from app.policy.models import PolicyAction
from app.schemas.complaint import ComplaintCreateRequest
from app.schemas.master_data import MasterDataImportRequest

pytestmark = pytest.mark.integration

BACKEND_DIR = Path(__file__).resolve().parents[2]


def _migrate_head(pg_uri: str) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", pg_uri)
    command.upgrade(cfg, "head")


@pytest.fixture(scope="module")
def pg_stage_b_uri(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """Isolated PostgreSQL cluster migrated through 0007_phase9_security."""
    data_dir = tmp_path_factory.mktemp("pg_stage_b")
    server = get_server(str(data_dir))
    uri = server.get_uri()
    _migrate_head(uri)
    try:
        yield uri
    finally:
        server.cleanup()


@pytest.fixture
async def pg_stage_b_settings(pg_stage_b_uri: str) -> AsyncIterator[Settings]:
    settings = Settings.for_testing(
        database_url=pg_stage_b_uri,
        persistence_backend="postgres",
        database_pool_size=5,
        database_max_overflow=5,
        auth_signing_secret=SecretStr("pg-stage-b-secret-key-min-32-characters!!"),
        citizen_challenge_ttl_seconds=300,
        citizen_challenge_max_attempts=3,
    )
    yield settings
    dsn, args = build_asyncpg_engine_config(pg_stage_b_uri)
    engine = create_async_engine(dsn, connect_args=args)
    try:
        async with engine.begin() as conn:
            from tests.integration.pg_reset import reset_tables_for_test

            await reset_tables_for_test(
                conn,
                "TRUNCATE TABLE citizen_verification_challenges, policy_decisions, "
                "category_department_mappings, grievance_categories, departments, "
                "audit_logs, notifications, complaints CASCADE",
            )
    finally:
        await engine.dispose()


async def test_postgres_citizen_challenge_repository_lifecycle_and_http_flow(
    pg_stage_b_settings: Settings,
) -> None:
    """Verify PostgreSQLCitizenChallengeRepository persistence, lockout, expiry, and replay."""
    container = build_default_container(pg_stage_b_settings)
    if container.database_manager is not None:
        container.database_manager.initialize()

    sent_tg: list[tuple[str, str]] = []

    async def _capture_tg(ref: str, body: str) -> str:
        sent_tg.append((ref, body))
        return f"tg.{len(sent_tg)}"

    from app.models.enums import NotificationChannel
    from app.notifications.channels import TelegramNotificationSender

    container.notification_service._senders[NotificationChannel.TELEGRAM] = (
        TelegramNotificationSender(_capture_tg)
    )

    try:
        complaint = await container.complaint_service.create_complaint(
            ComplaintCreateRequest(
                originating_channel=Channel.TELEGRAM,
                channel_user_ref="pg-citizen-101",
                language=Language.EN,
                category_code="hostel_dining",
                description="PostgreSQL verified citizen authentication test grievance.",
                location="Hostel C",
                urgency=UrgencyLevel.NORMAL,
                confirmed_by_submitter=True,
            )
        )
        now = container.clock.now_utc()
        secret = "pg-stage-b-secret-key-min-32-characters!!"

        # Direct PostgreSQLCitizenChallengeRepository lockout + atomic replay checks
        ch_repo = container.citizen_challenge_repository
        code_raw = "654321"
        chal_id = uuid4()
        await ch_repo.create(
            CitizenChallengeRecord(
                challenge_id=chal_id,
                complaint_id=complaint.complaint_id,
                originating_channel=Channel.TELEGRAM,
                channel_user_ref="pg-citizen-101",
                code_hash=hash_verification_challenge(
                    code=code_raw,
                    challenge_id=str(chal_id),
                    secret=secret,
                ),
                max_attempts=2,
                expires_at=now + timedelta(minutes=5),
                created_at=now,
            )
        )
        first_fail = await ch_repo.increment_failed_attempt(
            challenge_id=chal_id, max_attempts=2, attempted_at=now + timedelta(seconds=1)
        )
        assert first_fail.attempt_count == 1
        assert first_fail.invalidated_at is None
        locked = await ch_repo.increment_failed_attempt(
            challenge_id=chal_id, max_attempts=2, attempted_at=now + timedelta(seconds=2)
        )
        assert locked.attempt_count == 2
        assert locked.invalidated_at is not None
        assert (
            await ch_repo.mark_consumed(
                challenge_id=chal_id, consumed_at=now + timedelta(seconds=3)
            )
            is None
        )

        # End-to-end HTTP challenge + single-use session flow over PostgreSQL
        app = create_app(settings=pg_stage_b_settings, container=container)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            ch = await client.post(
                "/api/v1/auth/citizen/challenge",
                json={
                    "complaint_id": complaint.complaint_id,
                    "originating_channel": "telegram",
                    "channel_user_ref": "pg-citizen-101",
                },
            )
            assert ch.status_code == 200
            otp_match = re.search(r"\b(\d{6})\b", sent_tg[-1][1])
            assert otp_match is not None
            otp = otp_match.group(1)

            sess = await client.post(
                "/api/v1/auth/citizen/session",
                json={
                    "complaint_id": complaint.complaint_id,
                    "originating_channel": "telegram",
                    "channel_user_ref": "pg-citizen-101",
                    "challenge_id": ch.json()["challenge_id"],
                    "verification_code": otp,
                },
            )
            assert sess.status_code == 200
            assert "access_token" in sess.json()

            # Replay against live PostgreSQL must fail atomically
            replay = await client.post(
                "/api/v1/auth/citizen/session",
                json={
                    "complaint_id": complaint.complaint_id,
                    "originating_channel": "telegram",
                    "channel_user_ref": "pg-citizen-101",
                    "challenge_id": ch.json()["challenge_id"],
                    "verification_code": otp,
                },
            )
            assert replay.status_code == 401
    finally:
        await container.aclose()


async def test_postgres_subcategory_policy_inheritance_persists_cleanly(
    pg_stage_b_settings: Settings,
) -> None:
    """Verify PostgreSQL stores resolved subcategory and conservative sensitive flags."""
    container = build_default_container(pg_stage_b_settings)
    if container.database_manager is not None:
        container.database_manager.initialize()

    try:
        md = await container.master_data_service.validate_or_import(
            MasterDataImportRequest(
                departments_csv=(
                    "department_code,department_name,description,jurisdiction,taluka,is_active\n"
                    "dept_hostel,Hostel Ops,Hostel operations,Pune District,,true\n"
                    "dept_icc,ICC Cell,Confidential safety cell,Pune District,,true\n"
                ),
                categories_csv=(
                    "category_code,category_name,subcategory_code,subcategory_name,"
                    "department_code,description,is_sensitive,requires_identity_hiding,"
                    "requires_human_review,auto_resolution_allowed,default_sla_days,is_active\n"
                    "safety_single,Safety Single,harassment_pg,PG Harassment,dept_icc,"
                    "Single sensitive subcategory,true,true,true,false,2,true\n"
                    "mixed_cat,Mixed Category,routine_sub,Routine Sub,dept_hostel,"
                    "Routine subcategory,false,false,false,true,5,true\n"
                    "mixed_cat,Mixed Category,sensitive_sub,Sensitive Sub,dept_icc,"
                    "Sensitive subcategory,true,true,true,false,2,true\n"
                ),
                mappings_csv=(
                    "category_code,subcategory_code,department_code,jurisdiction,taluka,"
                    "priority,is_primary,is_active\n"
                    "safety_single,harassment_pg,dept_icc,Pune District,,1,true,true\n"
                    "mixed_cat,routine_sub,dept_hostel,Pune District,,1,true,true\n"
                    "mixed_cat,sensitive_sub,dept_icc,Pune District,,1,true,true\n"
                ),
                source_version="pg-task2-v1",
                dry_run=False,
            ),
            actor_id="ADM-PG-STAGE-B",
        )
        assert md.valid is True

        c_single = await container.complaint_service.create_complaint(
            ComplaintCreateRequest(
                originating_channel=Channel.TELEGRAM,
                channel_user_ref="pg-secret-reporter-9191",
                language=Language.EN,
                category_code="safety_single",
                description="Single sensitive subcategory persisted in PostgreSQL.",
                location="Block E",
                urgency=UrgencyLevel.URGENT,
                confirmed_by_submitter=True,
            )
        )
        decs_single = await container.policy_repository.list_decisions_for_complaint(
            c_single.complaint_id, limit=1
        )
        assert len(decs_single) == 1
        assert decs_single[0].subcategory_code == "harassment_pg"
        assert decs_single[0].sensitive is True
        assert decs_single[0].identity_hiding_required is True
        assert decs_single[0].requires_human_review is True
        assert decs_single[0].auto_resolution_allowed is False
        assert decs_single[0].protected_identity_preview == "*********************91"

        c_mixed = await container.complaint_service.create_complaint(
            ComplaintCreateRequest(
                originating_channel=Channel.TELEGRAM,
                channel_user_ref="pg-mixed-reporter-4455",
                language=Language.EN,
                category_code="mixed_cat",
                description="Mixed category submitted without explicit subcategory.",
                location="Block F",
                urgency=UrgencyLevel.HIGH,
                confirmed_by_submitter=True,
            )
        )
        decs_mixed = await container.policy_repository.list_decisions_for_complaint(
            c_mixed.complaint_id, limit=1
        )
        assert len(decs_mixed) == 1
        assert decs_mixed[0].subcategory_code is None
        assert decs_mixed[0].sensitive is True
        assert decs_mixed[0].identity_hiding_required is True
        assert decs_mixed[0].requires_human_review is True
        assert decs_mixed[0].auto_resolution_allowed is False
        assert decs_mixed[0].selected_department is None
        assert PolicyAction.AUTO_ROUTE_DEPARTMENT in decs_mixed[0].blocked_actions
        assert c_mixed.status == ComplaintStatus.AWAITING_REVIEW
    finally:
        await container.aclose()
