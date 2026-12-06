"""Live PostgreSQL + pgvector End-to-End tests for Phase 8 Scenarios A through F."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from pgserver.postgres_server import get_server
from pydantic import SecretStr

from alembic import command
from app.api.container import build_default_container
from app.channels.whatsapp.client import MockWhatsAppTransport
from app.core.config import Settings
from app.main import create_app
from app.models.enums import Channel, Language, NotificationChannel, UrgencyLevel
from app.notifications.channels import TelegramNotificationSender
from app.schemas.complaint import ComplaintCreateRequest
from app.schemas.historical import HistoricalImportRequest
from app.schemas.master_data import MasterDataImportRequest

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
                "id": "waba-e2e",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"phone_number_id": "99001122"},
                            "messages": [
                                {
                                    "from": wa_id,
                                    "id": msg_id,
                                    "timestamp": str(int(time.time())),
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
def pg_phase8_uri(tmp_path: Path) -> Iterator[str]:
    """Isolated local PostgreSQL + pgvector instance migrated through 0006."""
    server = get_server(str(tmp_path / "pg_phase8_data"))
    try:
        uri = server.get_uri()
        asyncio.run(asyncio.to_thread(command.upgrade, _make_alembic_config(uri), "head"))
        yield uri
    finally:
        server.cleanup()


@pytest.fixture
async def pg_phase8_settings(pg_phase8_uri: str) -> AsyncIterator[Settings]:
    """Settings targeting the clean PostgreSQL instance with Phase 8 config."""
    yield Settings.for_testing(
        database_url=pg_phase8_uri,
        persistence_backend="postgres",
        database_pool_size=5,
        database_max_overflow=5,
        auth_signing_secret=SecretStr("phase8-e2e-postgres-signing-secret-min-32"),
        auth_demo_accounts_enabled=True,
        auth_demo_password=SecretStr("e2e-staff-secret"),
        telegram_webhook_secret=SecretStr("tg-e2e-secret"),
        whatsapp_verify_token=SecretStr("wa-e2e-verify"),
        whatsapp_app_secret=SecretStr("wa-e2e-app-secret"),
        whatsapp_webhook_signature_required=True,
        whatsapp_provider="mock",
        ai_provider="mock",
        embedding_provider="mock",
        prediction_enabled=True,
        prediction_min_historical_samples=5,
        prediction_min_department_samples=5,
        prediction_department_backlog_alert_count=4,
        observability_enabled=True,
    )


async def test_phase8_e2e_all_six_scenarios_a_through_f_on_postgres(
    pg_phase8_settings: Settings,
) -> None:
    """Exercise Scenarios A-F end-to-end across backend, PostgreSQL, channels, and portal."""
    seed_container = build_default_container(pg_phase8_settings)
    if seed_container.database_manager is not None:
        seed_container.database_manager.initialize()

    # Seed authoritative institutional master data including a sensitive harassment category
    depts_csv = (
        "department_code,department_name,description,jurisdiction,taluka,is_active\n"
        "hostel,Hostel Administration,Hostel maintenance unit,Pune District,Haveli,true\n"
        "safety_cell,Internal Safety Committee,Confidential grievance cell,Pune District,,true\n"
    )
    cats_csv = (
        "category_code,category_name,subcategory_code,subcategory_name,department_code,"
        "description,is_sensitive,requires_identity_hiding,requires_human_review,"
        "auto_resolution_allowed,default_sla_days,is_active\n"
        "hostel_dining,Hostel & Dining,water_supply,Water Supply,hostel,"
        "Hostel water electricity and mess utilities,false,false,false,false,5,true\n"
        "campus_safety,Campus Safety & Harassment,harassment_report,Harassment Report,"
        "safety_cell,Confidential harassment and safety reports,true,true,true,false,2,true\n"
    )
    map_csv = (
        "category_code,subcategory_code,department_code,jurisdiction,taluka,priority,"
        "is_primary,is_active\n"
        "hostel_dining,water_supply,hostel,Pune District,Haveli,1,true,true\n"
        "campus_safety,harassment_report,safety_cell,Pune District,,1,true,true\n"
    )
    try:
        md_res = await seed_container.master_data_service.validate_or_import(
            MasterDataImportRequest(
                categories_csv=cats_csv,
                departments_csv=depts_csv,
                mappings_csv=map_csv,
                source_version="e2e-phase8-v1",
                dry_run=False,
            ),
            actor_id="ADM-SEED",
        )
        assert md_res.valid is True

        # Seed slice of historical corpus for RAG & SLA model inference
        lines = HIST_CSV.read_text(encoding="utf-8").splitlines()
        sample_hist_csv = "\n".join(lines[:180]) + "\n"
        hist_res = await seed_container.historical_import_service.validate_or_import(
            HistoricalImportRequest(
                csv_content=sample_hist_csv,
                source_version="e2e-hist-v1",
                generate_embeddings=True,
            ),
            actor_id="ADM-SEED",
            dry_run=False,
        )
        assert hist_res.valid is True

        # Seed backlog complaints to drive high SLA breach probability for Scenario D
        for i in range(6):
            await seed_container.complaint_service.create_complaint(
                ComplaintCreateRequest(
                    originating_channel=Channel.WEB,
                    channel_user_ref=f"backlog-stu-{i}",
                    language=Language.EN,
                    category_code="hostel_dining",
                    description=f"Pending hostel pipe pressure issue batch record {i}.",
                    location="Hostel Block B",
                    urgency=UrgencyLevel.HIGH,
                    confirmed_by_submitter=True,
                )
            )
    finally:
        await seed_container.aclose()

    runtime_container = build_default_container(pg_phase8_settings)
    tg_otps: list[tuple[str, str]] = []

    async def _capture_tg_otp(ref: str, body: str) -> str:
        tg_otps.append((ref, body))
        return f"tg.e2e.{len(tg_otps)}"

    runtime_container.notification_service._senders[NotificationChannel.TELEGRAM] = (
        TelegramNotificationSender(dispatcher=_capture_tg_otp)
    )
    app = create_app(settings=pg_phase8_settings, container=runtime_container)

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
            wa_transport = runtime_container.whatsapp_transport
            assert isinstance(wa_transport, MockWhatsAppTransport)
            param = wa_transport.sent_messages[-1].body_parameters[1]
            otp_match = re.search(r"(\d{6})", param)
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
        # Staff authentication
        officer_tok = client.post(
            "/api/v1/auth/login",
            json={"username": "officer", "password": "e2e-staff-secret"},
        ).json()["access_token"]
        supervisor_tok = client.post(
            "/api/v1/auth/login",
            json={"username": "supervisor", "password": "e2e-staff-secret"},
        ).json()["access_token"]
        off_h = {"Authorization": f"Bearer {officer_tok}"}
        sup_h = {"Authorization": f"Bearer {supervisor_tok}"}

        # ------------------------------------------------------------------
        # Scenario A: Telegram citizen journey (/triage + confirm)
        # ------------------------------------------------------------------
        tg_headers = {"X-Telegram-Bot-Api-Secret-Token": "tg-e2e-secret"}
        for upd_id, txt in (
            (101, "/triage Water pipe broken inside Hostel Block B washroom for 3 days"),
        ):
            r = client.post(
                "/api/v1/channels/telegram/webhook",
                headers=tg_headers,
                json={
                    "update_id": upd_id,
                    "message": {
                        "message_id": upd_id,
                        "date": 1796299200,
                        "chat": {"id": 880100, "type": "private"},
                        "from": {"id": 880100, "is_bot": False, "first_name": "Rohan"},
                        "text": txt,
                    },
                },
            )
            assert r.status_code == 200

        # Confirm AI-triaged Telegram draft
        tg_confirm = client.post(
            "/api/v1/channels/telegram/webhook",
            headers=tg_headers,
            json={
                "update_id": 102,
                "callback_query": {
                    "id": "cb-tg-confirm",
                    "chat_instance": "ci-tg-880100",
                    "from": {"id": 880100, "is_bot": False, "first_name": "Rohan"},
                    "message": {
                        "message_id": 10,
                        "date": 1796299210,
                        "chat": {"id": 880100, "type": "private"},
                    },
                    "data": "action:confirm",
                },
            },
        )
        assert tg_confirm.status_code == 200

        # Citizen 1 logs in using complaint_id + telegram ref
        tg_queue = client.get(
            "/api/v1/staff/complaints?originating_channel=telegram",
            headers=off_h,
        ).json()["items"]
        assert len(tg_queue) == 1
        cid_telegram = tg_queue[0]["complaint_id"]
        assert cid_telegram.startswith("HF-2026-")

        cit1_tok = _citizen_otp_login(
            client,
            complaint_id=cid_telegram,
            channel="telegram",
            ref="880100",
        )
        cit1_h = {"Authorization": f"Bearer {cit1_tok}"}
        assert (
            client.get(f"/api/v1/citizen/complaints/{cid_telegram}", headers=cit1_h).status_code
            == 200
        )

        # ------------------------------------------------------------------
        # Scenario B: WhatsApp citizen journey using the SAME backend pipeline
        # ------------------------------------------------------------------
        wa_turns = [
            "start",
            "1",
            "Severe water leak in Hostel Block B second floor washroom",
            "1",
            "Hostel Block B",
            "3",
            "CONFIRM",
        ]
        for idx, msg_text in enumerate(wa_turns, start=1):
            raw, hdrs = _sign_wa(
                _wa_text_webhook(
                    wa_id="919822001100",
                    msg_id=f"wamid.scenb.{idx}",
                    text=msg_text,
                ),
                "wa-e2e-app-secret",
            )
            w_res = client.post("/api/v1/channels/whatsapp/webhook", content=raw, headers=hdrs)
            assert w_res.status_code == 200
            assert w_res.json()["messages_processed"] == 1

        wa_queue = client.get(
            "/api/v1/staff/complaints?originating_channel=whatsapp",
            headers=off_h,
        ).json()["items"]
        assert len(wa_queue) == 1
        cid_whatsapp = wa_queue[0]["complaint_id"]
        assert cid_whatsapp.startswith("HF-2026-")
        assert cid_whatsapp != cid_telegram

        # Both Telegram & WhatsApp records appear side by side on Officer Dashboard API
        staff_queue = client.get("/api/v1/staff/complaints", headers=off_h).json()["items"]
        queue_ids = {item["complaint_id"] for item in staff_queue}
        assert cid_telegram in queue_ids
        assert cid_whatsapp in queue_ids

        # ------------------------------------------------------------------
        # Scenario C: Recurring civic incident preserves both individual IDs
        # ------------------------------------------------------------------
        inc_created = client.post(
            "/api/v1/incidents",
            headers=off_h,
            json={
                "title": "Hostel Block B water pipe leak cluster",
                "category_code": "hostel_dining",
                "jurisdiction": "Pune District",
                "locality": "Hostel Block B",
                "initial_complaint_id": cid_telegram,
                "linking_reason": "Primary water outage report from Hostel Block B.",
            },
        )
        assert inc_created.status_code == 201
        inc_id = inc_created.json()["incident_id"]

        assert (
            client.post(
                f"/api/v1/incidents/{inc_id}/complaints",
                headers=off_h,
                json={
                    "complaint_id": cid_whatsapp,
                    "relationship_type": "duplicate",
                    "linking_reason": "WhatsApp citizen reported the same Hostel Block B leak.",
                },
            ).status_code
            == 201
        )
        inc_members = client.get(f"/api/v1/incidents/{inc_id}/complaints", headers=off_h).json()
        member_ids = {item["complaint_id"] for item in inc_members["items"]}
        assert member_ids == {cid_telegram, cid_whatsapp}

        # ------------------------------------------------------------------
        # Scenario D: SLA risk & human-authorized proactive escalation
        # ------------------------------------------------------------------
        detail_res = client.get(f"/api/v1/staff/complaints/{cid_whatsapp}", headers=off_h)
        assert detail_res.status_code == 200
        detail_json = detail_res.json()
        assert detail_json["sla_prediction"] is not None
        assert detail_json["sla_prediction"]["is_experimental"] is True
        assert detail_json["historical_evidence"] is not None

        refreshed = client.post("/api/v1/recommendations/refresh", headers=off_h)
        assert refreshed.status_code == 200
        recs = refreshed.json()["items"]
        assert len(recs) >= 1
        target_rec = recs[0]
        assert target_rec["requires_human_authorization"] is True

        # Supervisor authorizes recommendation
        reviewed = client.post(
            f"/api/v1/recommendations/{target_rec['recommendation_id']}/review",
            headers=sup_h,
            json={"decision": "approved", "review_notes": "Escalating per SLA risk evidence."},
        )
        assert reviewed.status_code == 200
        assert reviewed.json()["status"] == "approved"

        # ------------------------------------------------------------------
        # Scenario E: Clarification & Resolution Dispute Reopening
        # ------------------------------------------------------------------
        # Citizen 2 obtains scoped token
        cit2_tok = _citizen_otp_login(
            client,
            complaint_id=cid_whatsapp,
            channel="whatsapp",
            ref="919822001100",
        )
        cit2_h = {"Authorization": f"Bearer {cit2_tok}"}

        assert (
            client.post(
                f"/api/v1/complaints/{cid_whatsapp}/request-clarification",
                headers=off_h,
                json={"question": "Please share the exact washroom wing on floor 2."},
            ).status_code
            == 201
        )
        assert (
            client.post(
                f"/api/v1/citizen/complaints/{cid_whatsapp}/clarify",
                headers=cit2_h,
                json={"response_text": "East wing washroom near stair B."},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/complaints/{cid_whatsapp}/propose-resolution",
                headers=off_h,
                json={"resolution_summary": "Replaced leaking valve in East wing washroom."},
            ).status_code
            == 200
        )
        disputed = client.post(
            f"/api/v1/citizen/complaints/{cid_whatsapp}/resolution/dispute",
            headers=cit2_h,
            json={"reason": "Water pipe is still dripping after repair attempt."},
        )
        assert disputed.status_code == 200
        assert disputed.json()["status"] == "reopened"
        assert disputed.json()["dispute_count"] == 1

        staff_after_dispute = client.get(
            f"/api/v1/staff/complaints/{cid_whatsapp}",
            headers=off_h,
        ).json()
        assert staff_after_dispute["status"] == "reopened"
        audit_actions = {entry["action"] for entry in staff_after_dispute["audit_entries"]}
        assert {"resolution_disputed", "complaint_reopened"}.issubset(audit_actions)

        # ------------------------------------------------------------------
        # Scenario F: Sensitive grievance safeguards & masked notifications
        # ------------------------------------------------------------------
        sens_submit = client.post(
            "/api/v1/complaints",
            headers=off_h,
            json={
                "originating_channel": "whatsapp",
                "channel_user_ref": "919800000099",
                "language": "en",
                "category_code": "campus_safety",
                "description": (
                    "Confidential harassment report involving hostel corridor late night."
                ),
                "location": "Hostel Corridor",
                "urgency": "urgent",
                "confirmed_by_submitter": True,
            },
        )
        assert sens_submit.status_code == 201
        cid_sensitive = sens_submit.json()["complaint_id"]

        sens_detail = client.get(f"/api/v1/staff/complaints/{cid_sensitive}", headers=off_h).json()
        assert sens_detail["masked_reporter_ref"].endswith("0099")
        assert not sens_detail["masked_reporter_ref"].startswith("9198")
        assert sens_detail["policy_decisions"][0]["sensitive"] is True
        assert sens_detail["policy_decisions"][0]["requires_human_review"] is True

        # Regular officer CANNOT close/resolve a sensitive grievance directly (403)
        close_attempt = client.post(
            f"/api/v1/complaints/{cid_sensitive}/status",
            headers=off_h,
            json={"status": "closed", "reason": "Trying direct closure without supervisor."},
        )
        assert close_attempt.status_code == 403

        # Propose resolution & have sensitive citizen confirm -> must NOT auto-close!
        assert (
            client.post(
                f"/api/v1/complaints/{cid_sensitive}/propose-resolution",
                headers=off_h,
                json={"resolution_summary": "Preliminary support plan shared securely."},
            ).status_code
            == 200
        )
        cit_sens_tok = _citizen_otp_login(
            client,
            complaint_id=cid_sensitive,
            channel="whatsapp",
            ref="919800000099",
        )
        cit_sens_h = {"Authorization": f"Bearer {cit_sens_tok}"}

        cit_confirm = client.post(
            f"/api/v1/citizen/complaints/{cid_sensitive}/resolution/confirm",
            headers=cit_sens_h,
        )
        assert cit_confirm.status_code == 200
        # Sensitive case remains under_review until Supervisor/Admin human sign-off!
        assert cit_confirm.json()["status"] == "under_review"

        # Notifications MUST strictly redact sensitive description & identity
        sens_notifs = client.get("/api/v1/notifications", headers=cit_sens_h).json()["items"]
        assert len(sens_notifs) >= 1
        assert all(n["is_sensitive_redacted"] is True for n in sens_notifs)
        assert all("harassment" not in n["body"].lower() for n in sens_notifs)
        assert all("919800000099" not in n["body"] for n in sens_notifs)

        # Dashboard KPIs reflect real live PostgreSQL activity cleanly
        dash = client.get("/api/v1/staff/dashboard/summary", headers=sup_h).json()
        assert dash["total_complaints"] >= 9
        assert dash["reopened_complaints"] >= 1
        assert dash["active_incidents"] >= 1
