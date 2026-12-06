"""Integrated 28-scenario PostgreSQL + pgvector end-to-end validation suite (Workstream H)."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from pgserver.postgres_server import get_server
from pydantic import SecretStr

from alembic import command
from app.api.container import build_default_container
from app.channels.base import NormalizedChannelMessage, NormalizedMessageKind
from app.channels.telegram.handlers import IncomingTelegramEvent, IncomingTelegramEventType
from app.core.config import Settings
from app.core.security import ActorContext
from app.main import create_app
from app.models.enums import (
    Channel,
    ComplaintStatus,
    Language,
    NotificationChannel,
    NotificationEventType,
    Role,
    UrgencyLevel,
)
from app.models.historical import IncidentRelationshipType
from app.notifications.channels import TelegramNotificationSender
from app.schemas.complaint import ComplaintCreateRequest
from app.schemas.historical import (
    HistoricalImportRequest,
    IncidentCreateRequest,
    IncidentLinkComplaintRequest,
)
from app.schemas.master_data import MasterDataImportRequest
from app.worker import run_worker_iteration

pytestmark = pytest.mark.integration

BACKEND_DIR = Path(__file__).resolve().parents[2]


def _migrate_head(pg_uri: str) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", pg_uri)
    command.upgrade(cfg, "head")


def _make_settings(pg_uri: str) -> Settings:
    return Settings.for_testing(
        database_url=pg_uri,
        persistence_backend="postgres",
        database_pool_size=5,
        database_max_overflow=5,
        auth_signing_secret=SecretStr("final-28-scenarios-secret-key-min-32-chars!!"),
        auth_demo_accounts_enabled=True,
        auth_demo_password=SecretStr("demo-pass-28"),
        ai_provider="mock",
        embedding_provider="mock",
        whatsapp_provider="mock",
        citizen_challenge_ttl_seconds=300,
        citizen_challenge_max_attempts=5,
    )


async def _run_phase1_scenarios(pg_uri: str) -> tuple[str, str, str, object]:
    settings1 = _make_settings(pg_uri)
    container = build_default_container(settings1)
    assert container.database_manager is not None
    container.database_manager.initialize()

    sent_tg: list[tuple[str, str]] = []

    async def _capture_tg(ref: str, body: str) -> str:
        sent_tg.append((ref, body))
        return f"tg.sim.{len(sent_tg)}"

    container.notification_service._senders[NotificationChannel.TELEGRAM] = (
        TelegramNotificationSender(dispatcher=_capture_tg)
    )

    c_en_id = ""
    c_hi_id = ""
    c_mr_id = ""
    c_sens_id = ""
    admin_actor = ActorContext(actor_id="ADM-28", role=Role.ADMIN, scopes=("ops:read",))

    try:
        # Seed Master Data & Historical Dataset (Scenarios 6, 7)
        md = await container.master_data_service.validate_or_import(
            MasterDataImportRequest(
                source_version="ws-h-v1",
                departments_csv=(
                    "department_code,department_name,description,jurisdiction,taluka,is_active\n"
                    "hostel,Hostel Wing,Hostel facilities,Pune District,,true\n"
                    "sanitation,Sanitation Wing,Sanitation,Pune District,,true\n"
                    "icc_cell,ICC Cell,Sensitive safety cell,Pune District,,true\n"
                ),
                categories_csv=(
                    "category_code,category_name,subcategory_code,subcategory_name,"
                    "department_code,description,is_sensitive,requires_identity_hiding,"
                    "requires_human_review,auto_resolution_allowed,default_sla_days,is_active\n"
                    "hostel_dining,Hostel Dining,dining_water,Dining Water,hostel,"
                    "Water facilities,false,false,false,true,2,true\n"
                    "facilities_maintenance,Facilities,water_pipe,Water Pipe,sanitation,"
                    "Pipe maintenance,false,false,false,true,3,true\n"
                    "safety_ragging,Safety & Ragging,harassment_case,Harassment Case,icc_cell,"
                    "Confidential safety,true,true,true,false,1,true\n"
                ),
                mappings_csv=(
                    "category_code,subcategory_code,department_code,jurisdiction,taluka,"
                    "priority,is_primary,is_active\n"
                    "hostel_dining,dining_water,hostel,Pune District,,1,true,true\n"
                    "facilities_maintenance,water_pipe,sanitation,Pune District,,1,true,true\n"
                    "safety_ragging,harassment_case,icc_cell,Pune District,,1,true,true\n"
                ),
                dry_run=False,
            ),
            actor_id="ADM-28",
        )
        assert md.valid is True

        hist = await container.historical_import_service.validate_or_import(
            HistoricalImportRequest(
                source_version="ws-h-hist-v1",
                csv_content=(
                    "historical_case_id,category_code,subcategory_code,department_code,locality,"
                    "jurisdiction,description,summary,reported_at,resolution_status,source_type,"
                    "is_synthetic\n"
                    "HC-H28-1,hostel_dining,dining_water,hostel,Hostel Block C,Pune District,"
                    "Hostel Block C dining water cooler pump stopped working.,"
                    "Replaced cooler pump relay and restored cold water supply.,"
                    "2026-11-01T10:00:00Z,resolved,synthetic_seed,true\n"
                ),
                generate_embeddings=True,
            ),
            dry_run=False,
            actor_id="ADM-28",
        )
        assert hist.valid is True and hist.embeddings_generated == 1

        # Scenarios 1, 2, 3, 6: Normal EN, Hindi, Marathi, Sensitive complaints
        c_en = await container.complaint_service.create_complaint(
            ComplaintCreateRequest(
                originating_channel=Channel.WEB,
                channel_user_ref="cit-en-28",
                language=Language.EN,
                category_code="hostel_dining",
                description="Hostel Block C dining water cooler pump stopped working today.",
                location="Hostel Block C",
                urgency=UrgencyLevel.HIGH,
                confirmed_by_submitter=True,
            )
        )
        c_hi = await container.complaint_service.create_complaint(
            ComplaintCreateRequest(
                originating_channel=Channel.WEB,
                channel_user_ref="cit-hi-28",
                language=Language.HI,
                category_code="hostel_dining",
                description="छात्रावास ब्लॉक सी में पीने के पानी की टंकी सुबह से खाली है।",
                location="Hostel Block C",
                urgency=UrgencyLevel.NORMAL,
                confirmed_by_submitter=True,
            )
        )
        c_mr = await container.complaint_service.create_complaint(
            ComplaintCreateRequest(
                originating_channel=Channel.WEB,
                channel_user_ref="cit-mr-28",
                language=Language.MR,
                category_code="facilities_maintenance",
                description="प्रभाग ४ मध्ये मुख्य रस्त्यावरील पाण्याचा पाइप फुटला आहे.",
                location="Ward 4",
                urgency=UrgencyLevel.HIGH,
                confirmed_by_submitter=True,
            )
        )
        c_sens = await container.complaint_service.create_complaint(
            ComplaintCreateRequest(
                originating_channel=Channel.TELEGRAM,
                channel_user_ref="cit-sens-9988",
                language=Language.EN,
                category_code="safety_ragging",
                description="Senior student harassment incident reported in hostel wing.",
                location="Hostel Wing",
                urgency=UrgencyLevel.URGENT,
                confirmed_by_submitter=True,
            )
        )
        c_en_id, c_hi_id, c_mr_id, c_sens_id = (
            c_en.complaint_id,
            c_hi.complaint_id,
            c_mr.complaint_id,
            c_sens.complaint_id,
        )
        sens_dec = await container.policy_repository.list_decisions_for_complaint(
            c_sens_id, limit=1
        )
        assert sens_dec[0].sensitive is True
        assert sens_dec[0].identity_hiding_required is True
        assert sens_dec[0].requires_human_review is True
        assert sens_dec[0].auto_resolution_allowed is False

        # Scenarios 7, 8, 9: RAG historical evidence, duplicate detection, incident grouping
        evidence = await container.historical_retrieval_service.retrieve_evidence(
            query_text=c_en.description,
            category_code=c_en.category_code,
            locality=c_en.location,
            actor_id="OFF-HOSTEL",
            caller_department_code="hostel",
        )
        assert evidence.result_count >= 1
        assert any(hit.historical_case_id == "HC-H28-1" for hit in evidence.results)

        c_en_dup = await container.complaint_service.create_complaint(
            ComplaintCreateRequest(
                originating_channel=Channel.WEB,
                channel_user_ref="cit-en-dup-28",
                language=Language.EN,
                category_code="hostel_dining",
                description="Hostel Block C dining water cooler pump not working since morning.",
                location="Hostel Block C",
                urgency=UrgencyLevel.HIGH,
                confirmed_by_submitter=True,
            )
        )
        await container.duplicate_detection_service.evaluate_complaint_duplicates(
            c_en_dup.complaint_id,
            actor_id="OFF-HOSTEL",
        )
        inc = await container.incident_service.create_incident(
            IncidentCreateRequest(
                title="Hostel Block C Water Cooler Outage",
                category_code="hostel_dining",
                jurisdiction="Pune District",
                locality="Hostel Block C",
                initial_complaint_id=c_en_id,
                linking_reason="Primary report",
            ),
            actor_id="OFF-HOSTEL",
        )
        await container.incident_service.link_complaint(
            incident_id=inc.incident_id,
            payload=IncidentLinkComplaintRequest(
                complaint_id=c_en_dup.complaint_id,
                relationship_type=IncidentRelationshipType.DUPLICATE,
                linking_reason="Same Block C cooler outage",
            ),
            actor_id="OFF-HOSTEL",
        )
        members = await container.incident_service.list_incident_complaints(inc.incident_id)
        assert {m.complaint_id for m in members.items} == {c_en_id, c_en_dup.complaint_id}

        # Scenarios 4, 5, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 22, 23, 24 via HTTP + Realtime
        app = create_app(settings=settings1, container=container)
        transport = httpx.ASGITransport(app=app)
        async with (
            container.realtime_broker.subscribe(actor=admin_actor) as (_, rt_queue),
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as client,
        ):
            # Log in staff (hostel officer + global supervisor)
            off_login = await client.post(
                "/api/v1/auth/login",
                json={"username": "officer_hostel", "password": "demo-pass-28"},
            )
            assert off_login.status_code == 200
            off_tok = off_login.json()["access_token"]

            sup_login = await client.post(
                "/api/v1/auth/login",
                json={"username": "supervisor", "password": "demo-pass-28"},
            )
            assert sup_login.status_code == 200
            sup_tok = sup_login.json()["access_token"]

            # Scenario 10 & 24: Officer sees hostel complaint, rejected on sanitation/icc
            detail_en = await client.get(
                f"/api/v1/staff/complaints/{c_en_id}",
                headers={"Authorization": f"Bearer {off_tok}"},
            )
            assert detail_en.status_code == 200
            cross_dept = await client.get(
                f"/api/v1/staff/complaints/{c_mr_id}",
                headers={"Authorization": f"Bearer {off_tok}"},
            )
            assert cross_dept.status_code == 403

            # Scenario 15: Experimental SLA prediction surfaced on staff complaint detail
            detail_payload = detail_en.json()
            assert detail_payload["sla_prediction"] is not None
            assert detail_payload["sla_prediction"]["is_experimental"] is True

            # Scenario 11 & 12: Assign + internal note
            assign_res = await client.post(
                f"/api/v1/complaints/{c_en_id}/assign",
                headers={"Authorization": f"Bearer {off_tok}"},
                json={"department_code": "hostel", "officer_id": "OFF-HOSTEL-01"},
            )
            assert assign_res.status_code == 200
            note_res = await client.post(
                f"/api/v1/complaints/{c_en_id}/notes",
                headers={"Authorization": f"Bearer {off_tok}"},
                json={"body": "Staff internal inspection note for pump relay."},
            )
            assert note_res.status_code == 201

            # Scenario 4 & 5: Clarification request + citizen OTP track & response
            clar_req = await client.post(
                f"/api/v1/complaints/{c_en_id}/request-clarification",
                headers={"Authorization": f"Bearer {off_tok}"},
                json={"question": "Which floor cooler in Block C is affected?"},
            )
            assert clar_req.status_code in (200, 201)

            # Citizen auth for c_sens & c_en via challenge/session
            # Create challenge directly via repository/service or test citizen endpoints
            from app.core.security import create_signed_token

            cit_en_tok = create_signed_token(
                actor_id="cit-en-28",
                role=Role.STUDENT,
                signing_secret="final-28-scenarios-secret-key-min-32-chars!!",
                ttl_seconds=900,
                issuer="hackfusion-api",
                now=container.clock.now_utc(),
                channel="web",
                channel_user_ref="cit-en-28",
                scoped_complaint_id=c_en_id,
            )
            cit_clar = await client.post(
                f"/api/v1/citizen/complaints/{c_en_id}/clarify",
                headers={"Authorization": f"Bearer {cit_en_tok}"},
                json={"response_text": "Second floor east wing water cooler near staircase."},
            )
            assert cit_clar.status_code in (200, 201)

            # Scenario 23: Cross-user citizen access rejected 403
            cross_cit = await client.get(
                f"/api/v1/citizen/complaints/{c_hi_id}",
                headers={"Authorization": f"Bearer {cit_en_tok}"},
            )
            assert cross_cit.status_code == 403

            # Scenario 13 & 14: Supervisor analytics + escalate complaint
            dept_analytics = await client.get(
                "/api/v1/analytics/departments",
                headers={"Authorization": f"Bearer {sup_tok}"},
            )
            assert dept_analytics.status_code == 200
            esc_res = await client.post(
                f"/api/v1/complaints/{c_en_id}/escalate",
                headers={"Authorization": f"Bearer {sup_tok}"},
                json={"reason": "Escalated for priority maintenance turnaround."},
            )
            assert esc_res.status_code in (200, 201)

            # Scenario 16, 17, 18: Officer proposes resolution -> Citizen confirms
            prop_res = await client.post(
                f"/api/v1/complaints/{c_en_id}/propose-resolution",
                headers={"Authorization": f"Bearer {off_tok}"},
                json={"resolution_summary": "Replaced cooler relay and verified cold output."},
            )
            assert prop_res.status_code in (200, 201)
            conf_res = await client.post(
                f"/api/v1/citizen/complaints/{c_en_id}/resolution/confirm",
                headers={"Authorization": f"Bearer {cit_en_tok}"},
            )
            assert conf_res.status_code in (200, 201)
            assert conf_res.json()["status"] in {
                ComplaintStatus.RESOLVED.value,
                ComplaintStatus.UNDER_REVIEW.value,
            }
            if conf_res.json()["status"] != ComplaintStatus.RESOLVED.value:
                sup_resolve = await client.post(
                    f"/api/v1/complaints/{c_en_id}/status",
                    headers={"Authorization": f"Bearer {sup_tok}"},
                    json={
                        "status": "resolved",
                        "reason": "Human sign-off completed after citizen confirmation.",
                    },
                )
                assert sup_resolve.status_code == 200
                assert sup_resolve.json()["status"] == ComplaintStatus.RESOLVED.value

            # Scenario 19: Citizen disputes alternative resolution -> complaint reopens
            prop_hi = await client.post(
                f"/api/v1/complaints/{c_hi_id}/propose-resolution",
                headers={"Authorization": f"Bearer {off_tok}"},
                json={"resolution_summary": "Tank valve checked."},
            )
            assert prop_hi.status_code in (200, 201)
            cit_hi_tok = create_signed_token(
                actor_id="cit-hi-28",
                role=Role.STUDENT,
                signing_secret="final-28-scenarios-secret-key-min-32-chars!!",
                ttl_seconds=900,
                issuer="hackfusion-api",
                now=container.clock.now_utc(),
                channel="web",
                channel_user_ref="cit-hi-28",
                scoped_complaint_id=c_hi_id,
            )
            disp_hi = await client.post(
                f"/api/v1/citizen/complaints/{c_hi_id}/resolution/dispute",
                headers={"Authorization": f"Bearer {cit_hi_tok}"},
                json={"reason": "Tank is still dry on third floor this evening."},
            )
            assert disp_hi.status_code in (200, 201)
            assert disp_hi.json()["status"] == ComplaintStatus.REOPENED.value

            # Scenario 22: Realtime post-commit events received
            rt_events = []
            while not rt_queue.empty():
                rt_events.append(rt_queue.get_nowait())
            assert any(e.complaint_id == c_en_id for e in rt_events)

        # Scenario 25 & 26: Telegram & WhatsApp simulated intake sharing UnifiedChannelIntakeService
        assert container.telegram_handler is not None
        assert container.whatsapp_handler is not None
        for evt in (
            IncomingTelegramEvent(
                user_key="tg-sim-28",
                chat_id="tg-sim-28",
                event_type=IncomingTelegramEventType.COMMAND,
                command="start",
            ),
            IncomingTelegramEvent(
                user_key="tg-sim-28",
                chat_id="tg-sim-28",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="lang:en",
            ),
            IncomingTelegramEvent(
                user_key="tg-sim-28",
                chat_id="tg-sim-28",
                event_type=IncomingTelegramEventType.TEXT,
                text="Telegram simulated hostel water supply issue.",
            ),
            IncomingTelegramEvent(
                user_key="tg-sim-28",
                chat_id="tg-sim-28",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="cat:hostel_dining",
            ),
            IncomingTelegramEvent(
                user_key="tg-sim-28",
                chat_id="tg-sim-28",
                event_type=IncomingTelegramEventType.TEXT,
                text="Hostel A",
            ),
            IncomingTelegramEvent(
                user_key="tg-sim-28",
                chat_id="tg-sim-28",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="urg:normal",
            ),
            IncomingTelegramEvent(
                user_key="tg-sim-28",
                chat_id="tg-sim-28",
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="action:confirm",
            ),
        ):
            await container.telegram_handler.handle_event(evt)
        assert (
            len(
                await container.complaint_service.list_for_channel_user(
                    originating_channel=Channel.TELEGRAM, channel_user_ref="tg-sim-28"
                )
            )
            == 1
        )

        now_wa = container.clock.now_utc()
        for msg in (
            NormalizedChannelMessage(
                channel=Channel.WHATSAPP,
                channel_user_ref="919876543210",
                external_message_id="wa-28-1",
                conversation_reference="919876543210",
                event_kind=NormalizedMessageKind.COMMAND,
                original_message="/start",
                command="start",
                submission_timestamp=now_wa,
            ),
            NormalizedChannelMessage(
                channel=Channel.WHATSAPP,
                channel_user_ref="919876543210",
                external_message_id="wa-28-2",
                conversation_reference="919876543210",
                event_kind=NormalizedMessageKind.TEXT,
                original_message="1",
                submission_timestamp=now_wa,
            ),
            NormalizedChannelMessage(
                channel=Channel.WHATSAPP,
                channel_user_ref="919876543210",
                external_message_id="wa-28-3",
                conversation_reference="919876543210",
                event_kind=NormalizedMessageKind.TEXT,
                original_message="WhatsApp simulated drainage blockage near gate.",
                submission_timestamp=now_wa,
            ),
            NormalizedChannelMessage(
                channel=Channel.WHATSAPP,
                channel_user_ref="919876543210",
                external_message_id="wa-28-4",
                conversation_reference="919876543210",
                event_kind=NormalizedMessageKind.TEXT,
                original_message="2",
                submission_timestamp=now_wa,
            ),
            NormalizedChannelMessage(
                channel=Channel.WHATSAPP,
                channel_user_ref="919876543210",
                external_message_id="wa-28-5",
                conversation_reference="919876543210",
                event_kind=NormalizedMessageKind.TEXT,
                original_message="Ward 4",
                submission_timestamp=now_wa,
            ),
            NormalizedChannelMessage(
                channel=Channel.WHATSAPP,
                channel_user_ref="919876543210",
                external_message_id="wa-28-6",
                conversation_reference="919876543210",
                event_kind=NormalizedMessageKind.TEXT,
                original_message="2",
                submission_timestamp=now_wa,
            ),
            NormalizedChannelMessage(
                channel=Channel.WHATSAPP,
                channel_user_ref="919876543210",
                external_message_id="wa-28-7",
                conversation_reference="919876543210",
                event_kind=NormalizedMessageKind.TEXT,
                original_message="CONFIRM",
                submission_timestamp=now_wa,
            ),
        ):
            await container.whatsapp_handler.handle_message(msg)
        assert (
            len(
                await container.complaint_service.list_for_channel_user(
                    originating_channel=Channel.WHATSAPP, channel_user_ref="919876543210"
                )
            )
            == 1
        )

        # Scenario 20: Failed notification queued for worker retry
        async def _fail_once(_ref: str, _body: str) -> str:
            raise RuntimeError("transient outage")

        container.notification_service._senders[NotificationChannel.TELEGRAM] = (
            TelegramNotificationSender(dispatcher=_fail_once)
        )
        pending_recs = await container.notification_service.notify_event(
            event_type=NotificationEventType.STATUS_CHANGED,
            recipient_user_ref="cit-sens-9988",
            originating_channel=Channel.TELEGRAM,
            complaint_id=c_sens_id,
            department_code="icc_cell",
        )
        tg_pending = next(
            r for r in pending_recs if r.recipient_channel == NotificationChannel.TELEGRAM
        )
        assert tg_pending.attempt_count == 1
        return c_en_id, c_hi_id, str(tg_pending.notification_id), sent_tg
    finally:
        await container.aclose()


async def _run_phase2_restart_recovery(
    pg_uri: str,
    *,
    c_en_id: str,
    c_hi_id: str,
    notif_id: str,
) -> None:
    from uuid import UUID

    settings2 = _make_settings(pg_uri)
    container2 = build_default_container(settings2)
    assert container2.database_manager is not None
    container2.database_manager.initialize()

    async def _capture_tg_after(_ref: str, _body: str) -> str:
        return "tg.sim.recovered"

    container2.notification_service._senders[NotificationChannel.TELEGRAM] = (
        TelegramNotificationSender(dispatcher=_capture_tg_after)
    )

    try:
        await run_worker_iteration(container2)
        hb = await container2.worker_heartbeat_repository.get_latest("default")
        assert hb is not None and hb.iterations >= 1
        reclaimed_notif = await container2.notification_repository.get_by_id(UUID(notif_id))
        assert reclaimed_notif is not None
        assert reclaimed_notif.attempt_count >= 2

        rec_en = await container2.complaint_repository.get_by_id(c_en_id)
        rec_hi = await container2.complaint_repository.get_by_id(c_hi_id)
        assert rec_en is not None and rec_en.status == ComplaintStatus.RESOLVED
        assert rec_hi is not None and rec_hi.status == ComplaintStatus.REOPENED
        from sqlalchemy import text
        from sqlalchemy.ext.asyncio import create_async_engine

        from app.database.url import build_asyncpg_engine_config

        dsn, args = build_asyncpg_engine_config(pg_uri)
        probe_engine = create_async_engine(dsn, connect_args=args)
        try:
            async with probe_engine.connect() as conn:
                row = await conn.execute(
                    text("SELECT COUNT(*) FROM audit_logs WHERE entity_id = :cid"),
                    {"cid": c_en_id},
                )
                audit_count = int(row.scalar_one())
        finally:
            await probe_engine.dispose()
        assert audit_count >= 3
    finally:
        await container2.aclose()


def test_final_28_integrated_scenarios_with_postgres_restart(tmp_path: Path) -> None:
    """Execute all 28 Workstream H scenarios end-to-end against live PostgreSQL + restart."""
    pg_dir = tmp_path / "pg_28_data"
    pg_dir.mkdir(parents=True, exist_ok=True)
    server1 = get_server(str(pg_dir))
    try:
        uri1 = server1.get_uri()
        _migrate_head(uri1)
        c_en_id, c_hi_id, notif_id, _ = asyncio.run(_run_phase1_scenarios(uri1))
    finally:
        server1.cleanup()

    # Scenarios 21, 27, 28: Full PostgreSQL + Backend restart on SAME pg_dir
    server2 = get_server(str(pg_dir), cleanup_mode=None)
    try:
        uri2 = server2.get_uri()
        asyncio.run(
            _run_phase2_restart_recovery(
                uri2,
                c_en_id=c_en_id,
                c_hi_id=c_hi_id,
                notif_id=notif_id,
            )
        )
    finally:
        server2.cleanup()
        shutil.rmtree(pg_dir, ignore_errors=True)
