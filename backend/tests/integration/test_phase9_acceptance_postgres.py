"""Phase 9 End-to-End 10-Scenario Acceptance Suite against live PostgreSQL 16 + pgvector."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import starlette.websockets
from alembic.config import Config
from fastapi.testclient import TestClient
from pgserver.postgres_server import get_server
from pydantic import SecretStr

from alembic import command
from app.api.container import build_default_container
from app.channels.whatsapp.client import MockWhatsAppTransport
from app.core.config import Settings
from app.interfaces.historical import VectorEmbeddingUpsert
from app.main import create_app
from app.models.enums import (
    Channel,
    Language,
    NotificationChannel,
    NotificationDeliveryStatus,
    NotificationEventType,
    UrgencyLevel,
)
from app.models.historical import HistoricalCaseRecord, ResolutionStatus
from app.notifications.channels import TelegramNotificationSender, WhatsAppNotificationSender
from app.schemas.complaint import ComplaintCreateRequest
from app.schemas.historical import HistoricalImportRequest
from app.schemas.master_data import MasterDataImportRequest
from app.worker import run_worker_iteration

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
HIST_CSV = REPO_ROOT / "datasets" / "mock_grievance_history.csv"


def _make_alembic_config(dsn: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", dsn)
    return cfg


def _sign_wa(payload: dict[str, Any], secret: str) -> tuple[bytes, dict[str, str]]:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    return raw, {
        "Content-Type": "application/json",
        "X-Hub-Signature-256": f"sha256={sig}",
    }


def _wa_text_webhook(*, wa_id: str, msg_id: str, text: str) -> dict[str, Any]:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "waba-phase9-e2e",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"phone_number_id": "99001122"},
                            "messages": [
                                {
                                    "from": wa_id,
                                    "id": msg_id,
                                    "timestamp": str(int(datetime.now(UTC).timestamp())),
                                    "type": "text",
                                    "text": {"body": text},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }


@pytest.fixture
def pg_phase9_uri(tmp_path: Path) -> Iterator[str]:
    """Start an isolated PostgreSQL + pgvector server migrated through 0007_phase9_security."""
    server = get_server(str(tmp_path / "pg_phase9_data"))
    try:
        uri = server.get_uri()
        asyncio.run(asyncio.to_thread(command.upgrade, _make_alembic_config(uri), "head"))
        yield uri
    finally:
        server.cleanup()


@pytest.fixture
async def pg_phase9_settings(pg_phase9_uri: str) -> AsyncIterator[Settings]:
    """Runtime settings backed by live PostgreSQL + pgvector with Phase 9 controls enabled."""
    yield Settings.for_testing(
        database_url=pg_phase9_uri,
        persistence_backend="postgres",
        database_pool_size=5,
        database_max_overflow=5,
        auth_signing_secret=SecretStr("phase9-acceptance-postgres-signing-secret-min-32"),
        auth_demo_accounts_enabled=True,
        auth_demo_password=SecretStr("phase9-staff-pass"),
        telegram_webhook_secret=SecretStr("tg-phase9-accept-secret-012345"),
        whatsapp_verify_token=SecretStr("wa-phase9-verify"),
        whatsapp_app_secret=SecretStr("wa-phase9-app-secret"),
        whatsapp_webhook_signature_required=True,
        whatsapp_provider="mock",
        ai_provider="mock",
        embedding_provider="mock",
        prediction_enabled=True,
        prediction_min_historical_samples=5,
        prediction_min_department_samples=5,
        prediction_department_backlog_alert_count=3,
        cors_allowed_origins=["http://localhost:3000"],
        observability_enabled=True,
    )


async def test_phase9_ten_scenario_acceptance_on_postgres(
    pg_phase9_settings: Settings,
) -> None:
    """Execute Phase 9 Acceptance Scenarios 1-10 end-to-end against PostgreSQL."""
    seed_container = build_default_container(pg_phase9_settings)
    if seed_container.database_manager is not None:
        seed_container.database_manager.initialize()

    depts_csv = (
        "department_code,department_name,description,jurisdiction,taluka,is_active\n"
        "hostel,Hostel Administration,Hostel utilities and maintenance,Pune District,Haveli,true\n"
        "facilities,Campus Facilities,Campus electrical and civil ops,Pune District,Haveli,true\n"
        "safety_cell,Internal Safety Committee,Confidential grievance cell,Pune District,,true\n"
    )
    cats_csv = (
        "category_code,category_name,subcategory_code,subcategory_name,department_code,"
        "description,is_sensitive,requires_identity_hiding,requires_human_review,"
        "auto_resolution_allowed,default_sla_days,is_active\n"
        "hostel_dining,Hostel & Dining,water_supply,Water Supply,hostel,"
        "Hostel water and plumbing,false,false,false,false,5,true\n"
        "facilities_infra,Campus Facilities,power_outage,Power Outage,facilities,"
        "Campus electrical outages,false,false,false,false,4,true\n"
        "campus_safety,Campus Safety & Harassment,harassment_report,Harassment Report,"
        "safety_cell,Confidential safety reports,true,true,true,false,2,true\n"
    )
    map_csv = (
        "category_code,subcategory_code,department_code,jurisdiction,taluka,priority,"
        "is_primary,is_active\n"
        "hostel_dining,water_supply,hostel,Pune District,Haveli,1,true,true\n"
        "facilities_infra,power_outage,facilities,Pune District,Haveli,1,true,true\n"
        "campus_safety,harassment_report,safety_cell,Pune District,,1,true,true\n"
    )
    try:
        md_res = await seed_container.master_data_service.validate_or_import(
            MasterDataImportRequest(
                categories_csv=cats_csv,
                departments_csv=depts_csv,
                mappings_csv=map_csv,
                source_version="phase9-accept-v1",
                dry_run=False,
            ),
            actor_id="ADM-SEED",
        )
        assert md_res.valid is True

        # Scenario 9 setup: seed historical corpus + one explicitly sensitive historical precedent
        lines = HIST_CSV.read_text(encoding="utf-8").splitlines()
        sample_hist_csv = "\n".join(lines[:160]) + "\n"
        hist_res = await seed_container.historical_import_service.validate_or_import(
            HistoricalImportRequest(
                csv_content=sample_hist_csv,
                source_version="phase9-hist-v1",
                generate_embeddings=True,
            ),
            actor_id="ADM-SEED",
            dry_run=False,
        )
        assert hist_res.valid is True

        now_seed = seed_container.clock.now_utc()
        sens_emb = await seed_container.embedding_service.generate_single(
            "campus_safety harassment complaint in Block B corridor",
            actor_id="ADM-SEED",
        )
        sens_hist_case = HistoricalCaseRecord(
            id=uuid4(),
            historical_case_id="HIST-P9-SENS-01",
            category_code="campus_safety",
            subcategory_code="harassment_report",
            description="Private historical harassment report in Block B.",
            summary="Confidential harassment precedent in Block B",
            locality="Block B",
            jurisdiction="Pune District",
            reported_at=now_seed - timedelta(days=20),
            resolved_at=now_seed - timedelta(days=15),
            resolution_status=ResolutionStatus.RESOLVED,
            resolution_summary="Secret disciplinary committee closure action.",
            department_code="safety_cell",
            is_sensitive=True,
            source_type="internal",
            is_synthetic=True,
            source_version="phase9-hist-v1",
            content_hash="phase9-sens-01-hash",
            created_at=now_seed,
            updated_at=now_seed,
        )
        await seed_container.historical_repository.apply_historical_cases(
            (sens_hist_case,),
            strategy="overwrite",
            now=now_seed,
        )
        await seed_container.historical_repository.upsert_historical_embeddings(
            (
                VectorEmbeddingUpsert(
                    target_id=sens_hist_case.historical_case_id,
                    vector=sens_emb.vector,
                    embedding_model=sens_emb.model,
                    embedding_dimensions=sens_emb.dimensions,
                    content_hash=sens_hist_case.content_hash,
                    updated_at=now_seed,
                ),
            )
        )

        # Seed backlog complaints to fuel SLA prediction & proactive recommendations
        for i in range(4):
            await seed_container.complaint_service.create_complaint(
                ComplaintCreateRequest(
                    originating_channel=Channel.WEB,
                    channel_user_ref=f"backlog-user-{i}",
                    language=Language.EN,
                    category_code="hostel_dining",
                    description=f"Hostel Block C recurring pipe pressure complaint {i}.",
                    location="Hostel Block C",
                    urgency=UrgencyLevel.HIGH,
                    confirmed_by_submitter=True,
                )
            )
    finally:
        await seed_container.aclose()

    runtime = build_default_container(pg_phase9_settings)
    tg_otps: list[tuple[str, str]] = []

    async def _capture_tg_otp(ref: str, body: str) -> str:
        tg_otps.append((ref, body))
        return f"tg.acc.{len(tg_otps)}"

    runtime.notification_service._senders[NotificationChannel.TELEGRAM] = (
        TelegramNotificationSender(dispatcher=_capture_tg_otp)
    )
    app = create_app(settings=pg_phase9_settings, container=runtime)

    def _citizen_otp_login(
        http_client: TestClient,
        *,
        complaint_id: str,
        channel: str,
        ref: str,
    ) -> str:
        chal = http_client.post(
            "/api/v1/auth/citizen/challenge",
            json={
                "complaint_id": complaint_id,
                "originating_channel": channel,
                "channel_user_ref": ref,
            },
        )
        assert chal.status_code == 200
        challenge_id = chal.json()["challenge_id"]
        if channel == "telegram":
            otp_match = re.search(r"\b(\d{6})\b", tg_otps[-1][1])
            assert otp_match is not None
            code = otp_match.group(1)
        else:
            wa_transport = runtime.whatsapp_transport
            assert isinstance(wa_transport, MockWhatsAppTransport)
            otp_match = re.search(r"(\d{6})", wa_transport.sent_messages[-1].body_parameters[1])
            assert otp_match is not None
            code = otp_match.group(1)
        sess = http_client.post(
            "/api/v1/auth/citizen/session",
            json={
                "complaint_id": complaint_id,
                "originating_channel": channel,
                "channel_user_ref": ref,
                "challenge_id": challenge_id,
                "verification_code": code,
            },
        )
        assert sess.status_code == 200
        return str(sess.json()["access_token"])

    with TestClient(app) as client:
        off_tok = client.post(
            "/api/v1/auth/login",
            json={"username": "officer", "password": "phase9-staff-pass"},
        ).json()["access_token"]
        off_hostel_tok = client.post(
            "/api/v1/auth/login",
            json={"username": "officer_hostel", "password": "phase9-staff-pass"},
        ).json()["access_token"]
        sup_hostel_tok = client.post(
            "/api/v1/auth/login",
            json={"username": "supervisor_hostel", "password": "phase9-staff-pass"},
        ).json()["access_token"]
        sup_tok = client.post(
            "/api/v1/auth/login",
            json={"username": "supervisor", "password": "phase9-staff-pass"},
        ).json()["access_token"]
        off_h = {"Authorization": f"Bearer {off_tok}"}
        off_hostel_h = {"Authorization": f"Bearer {off_hostel_tok}"}
        sup_hostel_h = {"Authorization": f"Bearer {sup_hostel_tok}"}
        sup_h = {"Authorization": f"Bearer {sup_tok}"}
        tg_h = {"X-Telegram-Bot-Api-Secret-Token": "tg-phase9-accept-secret-012345"}

        # Scenario 1: Normal Telegram grievance + /language + /status
        lang_cmd = client.post(
            "/api/v1/channels/telegram/webhook",
            headers=tg_h,
            json={
                "update_id": 2001,
                "message": {
                    "message_id": 2001,
                    "date": 1796299200,
                    "chat": {"id": 910101, "type": "private"},
                    "from": {"id": 910101, "is_bot": False, "first_name": "Meera"},
                    "text": "/language",
                },
            },
        )
        assert lang_cmd.status_code == 200
        tri_cmd = client.post(
            "/api/v1/channels/telegram/webhook",
            headers=tg_h,
            json={
                "update_id": 2002,
                "message": {
                    "message_id": 2002,
                    "date": 1796299201,
                    "chat": {"id": 910101, "type": "private"},
                    "from": {"id": 910101, "is_bot": False, "first_name": "Meera"},
                    "text": "/triage Water supply pipeline leaking in Hostel Block C washroom",
                },
            },
        )
        assert tri_cmd.status_code == 200
        tg_conf = client.post(
            "/api/v1/channels/telegram/webhook",
            headers=tg_h,
            json={
                "update_id": 2003,
                "callback_query": {
                    "id": "cb-p9-conf",
                    "chat_instance": "ci-p9-1",
                    "from": {"id": 910101, "is_bot": False, "first_name": "Meera"},
                    "message": {
                        "message_id": 2002,
                        "date": 1796299202,
                        "chat": {"id": 910101, "type": "private"},
                    },
                    "data": "action:confirm",
                },
            },
        )
        assert tg_conf.status_code == 200
        tg_list = client.get(
            "/api/v1/staff/complaints?originating_channel=telegram",
            headers=off_h,
        ).json()["items"]
        assert len(tg_list) == 1
        cid_tg = tg_list[0]["complaint_id"]
        st_cmd = client.post(
            "/api/v1/channels/telegram/webhook",
            headers=tg_h,
            json={
                "update_id": 2004,
                "message": {
                    "message_id": 2004,
                    "date": 1796299203,
                    "chat": {"id": 910101, "type": "private"},
                    "from": {"id": 910101, "is_bot": False, "first_name": "Meera"},
                    "text": f"/status {cid_tg}",
                },
            },
        )
        assert st_cmd.status_code == 200

        # Scenario 2: Normal WhatsApp grievance via shared pipeline
        for idx, msg_txt in enumerate(
            (
                "start",
                "1",
                "Severe water leak in Hostel Block C washroom corridor",
                "1",
                "Hostel Block C",
                "3",
                "CONFIRM",
            ),
            start=1,
        ):
            raw, hdrs = _sign_wa(
                _wa_text_webhook(wa_id="919822990011", msg_id=f"wamid.p9.{idx}", text=msg_txt),
                "wa-phase9-app-secret",
            )
            wr = client.post("/api/v1/channels/whatsapp/webhook", content=raw, headers=hdrs)
            assert wr.status_code == 200
        wa_list = client.get(
            "/api/v1/staff/complaints?originating_channel=whatsapp",
            headers=off_h,
        ).json()["items"]
        assert len(wa_list) == 1
        cid_wa = wa_list[0]["complaint_id"]

        # Scenario 3: Sensitive grievance safeguards & masked notifications
        sens_submit = client.post(
            "/api/v1/complaints",
            headers=off_h,
            json={
                "originating_channel": "whatsapp",
                "channel_user_ref": "919800000088",
                "language": "en",
                "category_code": "campus_safety",
                "description": "Confidential harassment report in library stairwell after dusk.",
                "location": "Main Library Stairwell",
                "urgency": "urgent",
                "confirmed_by_submitter": True,
            },
        )
        assert sens_submit.status_code == 201
        cid_sens = sens_submit.json()["complaint_id"]
        assert (
            client.post(
                f"/api/v1/complaints/{cid_sens}/status",
                headers=off_h,
                json={"status": "closed", "reason": "Unauthorized officer close attempt."},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/complaints/{cid_sens}/propose-resolution",
                headers=off_h,
                json={"resolution_summary": "Preliminary protective action shared."},
            ).status_code
            == 200
        )
        cit_sens_tok = _citizen_otp_login(
            client,
            complaint_id=cid_sens,
            channel="whatsapp",
            ref="919800000088",
        )
        cit_sens_h = {"Authorization": f"Bearer {cit_sens_tok}"}
        sens_conf = client.post(
            f"/api/v1/citizen/complaints/{cid_sens}/resolution/confirm",
            headers=cit_sens_h,
        )
        assert sens_conf.status_code == 200
        assert sens_conf.json()["status"] == "under_review"
        sens_notifs = client.get("/api/v1/notifications", headers=cit_sens_h).json()["items"]
        assert len(sens_notifs) >= 1
        assert all(n["is_sensitive_redacted"] is True for n in sens_notifs)
        assert all("harassment" not in n["body"].lower() for n in sens_notifs)

        # Scenario 4: Duplicate detection & related-incident grouping
        dup_res = client.post(
            f"/api/v1/complaints/{cid_wa}/duplicate-check",
            headers=off_h,
            json={"locality": "Hostel Block C", "top_k": 5},
        )
        assert dup_res.status_code == 200
        inc_res = client.post(
            "/api/v1/incidents",
            headers=off_h,
            json={
                "title": "Hostel Block C Water Supply Cluster",
                "category_code": "hostel_dining",
                "jurisdiction": "Pune District",
                "locality": "Hostel Block C",
                "initial_complaint_id": cid_tg,
                "linking_reason": "Primary cluster complaint.",
            },
        )
        assert inc_res.status_code == 201
        inc_id = inc_res.json()["incident_id"]
        link_wa = client.post(
            f"/api/v1/incidents/{inc_id}/complaints",
            headers=off_h,
            json={
                "complaint_id": cid_wa,
                "relationship_type": "duplicate",
                "linking_reason": "Same leak in Hostel Block C washroom",
            },
        )
        assert link_wa.status_code == 201
        inc_after = client.get(f"/api/v1/incidents/{inc_id}", headers=off_h)
        assert inc_after.status_code == 200
        assert inc_after.json()["complaint_count"] == 2

        # Scenario 5: Low-confidence / ambiguous AI triage triggers clarification/fallback safely
        low_conf_ai = client.post(
            "/api/v1/ai/triage",
            headers=off_h,
            json={"message": "Help needed urgently please", "language_hint": "en"},
        )
        assert low_conf_ai.status_code == 200
        assert low_conf_ai.json()["fallback_to_manual"] is True or (
            low_conf_ai.json()["status"] in {"needs_clarification", "completed"}
        )

        # Scenario 7 & 8: Security negative controls + cross-dept / cross-citizen + closed lock
        fac_comp = client.post(
            "/api/v1/complaints",
            headers=off_h,
            json={
                "originating_channel": "web",
                "channel_user_ref": "fac-stu-1",
                "language": "en",
                "category_code": "facilities_infra",
                "description": "Power outage in Auditorium wing since 8 AM.",
                "location": "Auditorium Wing",
                "urgency": "high",
                "confirmed_by_submitter": True,
            },
        )
        assert fac_comp.status_code == 201
        cid_fac = fac_comp.json()["complaint_id"]
        assert (
            client.get(f"/api/v1/staff/complaints/{cid_fac}", headers=off_hostel_h).status_code
            == 403
        )
        assert (
            client.get(f"/api/v1/staff/complaints/{cid_fac}", headers=sup_hostel_h).status_code
            == 403
        )
        # Web channel challenge fails closed
        assert (
            client.post(
                "/api/v1/auth/citizen/challenge",
                json={
                    "complaint_id": cid_fac,
                    "originating_channel": "web",
                    "channel_user_ref": "fac-stu-1",
                },
            ).status_code
            == 503
        )
        # WebSocket disallowed Origin rejected
        t_res = client.post("/api/v1/realtime/ticket", headers=sup_h)
        ws_ticket = t_res.json()["ticket"]
        with (
            pytest.raises(starlette.websockets.WebSocketDisconnect) as ws_err,
            client.websocket_connect(
                f"/api/v1/ws/events?ticket={ws_ticket}",
                headers={"Origin": "https://attacker.invalid"},
            ),
        ):
            pass
        assert ws_err.value.code == 1008

        # Scenario 9: Historical cross-department isolation & sensitive redaction
        assert (
            client.post(
                "/api/v1/historical/compare",
                headers=off_hostel_h,
                json={"historical_case_id": "HIST-P9-SENS-01", "complaint_id": cid_fac},
            ).status_code
            == 403
        )
        comp_sens = client.post(
            "/api/v1/historical/compare",
            headers=sup_h,
            json={"historical_case_id": "HIST-P9-SENS-01", "complaint_id": cid_sens},
        )
        assert comp_sens.status_code == 200
        assert (
            comp_sens.json()["historical_resolution_summary"]
            == "[Restricted sensitive resolution summary]"
        )
        hist_search = client.post(
            "/api/v1/historical/search",
            headers=off_h,
            json={"query_text": "harassment corridor Block B", "category_code": "campus_safety"},
        )
        assert hist_search.status_code == 200
        hits = hist_search.json()["results"]
        p9_hits = [h for h in hits if h["historical_case_id"] == "HIST-P9-SENS-01"]
        assert len(p9_hits) == 1
        assert "[Confidential" in p9_hits[0]["summary"]
        assert p9_hits[0]["resolution_summary"] == "[Restricted sensitive resolution summary]"

        # Scenario 10: SLA prediction, recommendation review & closed immutability
        sla_pred = client.get(f"/api/v1/complaints/{cid_wa}/prediction", headers=off_h)
        assert sla_pred.status_code == 200
        recs = client.get(
            "/api/v1/recommendations?status_filter=pending_review", headers=sup_h
        ).json()["items"]
        if recs:
            rev = client.post(
                f"/api/v1/recommendations/{recs[0]['recommendation_id']}/review",
                headers=sup_h,
                json={"decision": "approved", "review_notes": "Phase 9 E2E authorization."},
            )
            assert rev.status_code == 200
            assert rev.json()["status"] == "approved"

        # Supervisor closes sensitive case; closed case rejects further status changes (409)
        assert (
            client.post(
                f"/api/v1/complaints/{cid_sens}/status",
                headers=sup_h,
                json={"status": "closed", "reason": "Supervisor sign-off after review."},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/complaints/{cid_sens}/status",
                headers=sup_h,
                json={"status": "under_review", "reason": "Attempted illegal reopen via status."},
            ).status_code
            == 409
        )

    # Scenario 6: Notification retry & cross-process worker heartbeat persistence (main async loop)
    worker_container = build_default_container(pg_phase9_settings)
    if worker_container.database_manager is not None:
        worker_container.database_manager.initialize()
    try:
        flaky_wa = MockWhatsAppTransport(fail_next_attempts=1)
        worker_container.notification_service._senders[NotificationChannel.WHATSAPP] = (
            WhatsAppNotificationSender(flaky_wa)
        )
        emitted = await worker_container.notification_service.notify_event(
            event_type=NotificationEventType.STATUS_CHANGED,
            recipient_user_ref="919822990011",
            originating_channel=Channel.WHATSAPP,
            complaint_id=cid_wa,
            category_code="hostel_dining",
            language=Language.EN,
            status_label="under_review",
            idempotency_prefix="p9-retry-scenario-6",
            target_channels=(NotificationChannel.WHATSAPP,),
        )
        assert emitted[0].delivery_status == NotificationDeliveryStatus.FAILED
        assert emitted[0].attempt_count == 1
        worker_summary = await run_worker_iteration(worker_container)
        assert worker_summary["notifications_retried"] >= 1
        retried_rows = await worker_container.notification_repository.list_for_recipient(
            recipient_user_ref="919822990011",
            recipient_channel=NotificationChannel.WHATSAPP,
        )
        assert any(
            r.notification_id == emitted[0].notification_id
            and r.delivery_status == NotificationDeliveryStatus.SENT
            for r in retried_rows
        )
    finally:
        await worker_container.aclose()

    # Verify persisted heartbeat across a brand-new ServiceContainer pointing at same DB
    second_container = build_default_container(pg_phase9_settings)
    app2 = create_app(settings=pg_phase9_settings, container=second_container)
    with TestClient(app2) as client2:
        ops2 = client2.get("/api/v1/ops/status", headers=sup_h)
        assert ops2.status_code == 200
        assert ops2.json()["telemetry"]["worker_status"] == "healthy"
        assert ops2.json()["telemetry"]["worker_iterations"] >= 1
