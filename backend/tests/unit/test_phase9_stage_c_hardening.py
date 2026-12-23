"""Comprehensive Phase 9 Stage C security and functional hardening unit tests (C1-C14)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import starlette.websockets
from fastapi.testclient import TestClient
from pydantic import SecretStr
from starlette.datastructures import Headers

from app.channels.base import NormalizedChannelMessage, NormalizedMessageKind
from app.channels.telegram.handlers import IncomingTelegramEvent, IncomingTelegramEventType
from app.channels.telegram.keyboards import category_keyboard
from app.core.config import Settings
from app.core.errors import ConflictError
from app.core.rate_limit import RateLimitMiddleware
from app.core.security import ActorContext, has_csv_formula_prefix
from app.embeddings.models import compute_content_hash
from app.historical.csv_importer import parse_historical_csv
from app.infrastructure.phase8_repository import InMemoryWorkerHeartbeatRepository
from app.main import create_app
from app.master_data.csv_importer import parse_master_data_csvs
from app.models.complaint import CategoryOption
from app.models.enums import (
    Channel,
    ComplaintStatus,
    Environment,
    Language,
    NotificationChannel,
    NotificationDeliveryStatus,
    NotificationEventType,
    Role,
    UrgencyLevel,
    WebhookProcessingStatus,
)
from app.models.historical import HistoricalCaseRecord, ResolutionStatus
from app.models.phase8 import (
    NotificationRecord,
    RealtimeEvent,
    WebhookEventRecord,
    WorkerHeartbeatRecord,
)
from app.models.prediction import (
    ProactiveRecommendationRecord,
    RecommendationTargetType,
    RecommendationType,
    RiskLevel,
)
from app.notifications.channels import TelegramNotificationSender
from app.realtime.broker import actor_can_receive_event
from app.schemas.complaint import ComplaintCreateRequest
from app.schemas.master_data import MasterDataImportRequest
from app.worker import run_worker_iteration
from tests.conftest import FixedClock, StubAuthVerifier, make_test_container

pytestmark = pytest.mark.unit


def _stage_c_settings(**overrides: object) -> Settings:
    defaults: dict[str, object] = {
        "auth_signing_secret": SecretStr("phase9-stage-c-secret-key-min-32-chars!!"),
        "auth_demo_accounts_enabled": False,
        "telegram_webhook_secret": SecretStr("tg-sec-stage-c-0123456789abcdef"),
        "whatsapp_verify_token": SecretStr("wa-verify-stage-c"),
        "whatsapp_app_secret": SecretStr("wa-app-secret-stage-c"),
        "whatsapp_webhook_signature_required": True,
        "whatsapp_webhook_max_age_seconds": 300,
        "whatsapp_provider": "mock",
        "cors_allowed_origins": ["http://localhost:3000"],
    }
    defaults.update(overrides)
    return Settings.for_testing(**defaults)


def _staff_verifier() -> StubAuthVerifier:
    return StubAuthVerifier(
        {
            "admin": ActorContext(
                actor_id="ADM-1",
                role=Role.ADMIN,
                scopes=("ops:read", "staff:read", "staff:write", "analytics:read"),
            ),
            "sup-hostel": ActorContext(
                actor_id="SUP-HOSTEL",
                role=Role.SUPERVISOR,
                department_code="hostel",
                scopes=("staff:read", "staff:write", "analytics:read"),
            ),
            "off-hostel": ActorContext(
                actor_id="OFF-HOSTEL",
                role=Role.OFFICER,
                department_code="hostel",
                scopes=("staff:read", "staff:write", "analytics:read"),
            ),
            "off-sanitation": ActorContext(
                actor_id="OFF-SAN",
                role=Role.OFFICER,
                department_code="sanitation",
                scopes=("staff:read", "staff:write", "analytics:read"),
            ),
        }
    )


def _wa_signature(secret: str, raw: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


# --- C1: Trusted-proxy right-to-left XFF parsing ---


def test_c1_xff_trusted_proxy_right_to_left_prevents_spoofing() -> None:
    async def _noop_app(scope: object, receive: object, send: object) -> None:
        return None

    # Untrusted peer ignores X-Forwarded-For even with trust_proxy_headers=True
    mw = RateLimitMiddleware(
        app=_noop_app,
        trust_proxy_headers=True,
        trusted_proxy_ips=("10.0.0.1", "10.0.0.2"),
    )
    ip_untrusted = mw._resolve_client_host(
        {"client": ("203.0.113.5", 4444)},
        Headers({"x-forwarded-for": "8.8.8.8, 198.51.100.22"}),
    )
    assert ip_untrusted == "203.0.113.5"

    # Trusted proxy peer walks right-to-left skipping configured trusted proxies
    ip_trusted = mw._resolve_client_host(
        {"client": ("10.0.0.1", 4444)},
        Headers({"x-forwarded-for": "8.8.8.8, 198.51.100.77, 10.0.0.2"}),
    )
    assert ip_trusted == "198.51.100.77"


# --- C2 & C3 & C5: Dept scoping, policy-routed staff queue, ops/incidents/headers/WS ---


async def test_c2_c3_c5_department_scoping_ops_incidents_headers_and_ws() -> None:
    clock = FixedClock(datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC))
    settings = _stage_c_settings()
    verifier = _staff_verifier()
    container = make_test_container(settings, clock=clock, auth_verifier=verifier)

    md_res = await container.master_data_service.validate_or_import(
        MasterDataImportRequest(
            source_version="c3-v1",
            departments_csv=(
                "department_code,department_name,description,jurisdiction,taluka,is_active\n"
                "hostel,Hostel Wing,Hostel facilities,Pune,,true\n"
                "sanitation,Sanitation Wing,Sanitation,Pune,,true\n"
            ),
            categories_csv=(
                "category_code,category_name,subcategory_code,subcategory_name,"
                "department_code,description,is_sensitive,requires_identity_hiding,"
                "requires_human_review,auto_resolution_allowed,default_sla_days,is_active\n"
                "hostel_dining,Hostel Dining,dining_water,Dining Water,hostel,"
                "Water facilities,false,false,false,true,2,true\n"
                "sanitation_drain,Sanitation Drain,open_drain,Open Drain,sanitation,"
                "Drainage repairs,false,false,false,true,1,true\n"
            ),
            mappings_csv=(
                "category_code,subcategory_code,department_code,jurisdiction,taluka,"
                "priority,is_primary,is_active\n"
                "hostel_dining,dining_water,hostel,Pune,,1,true,true\n"
                "sanitation_drain,open_drain,sanitation,Pune,,1,true,true\n"
            ),
            dry_run=False,
        ),
        actor_id="ADM-1",
    )
    assert md_res.valid is True

    c_hostel = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="cit-hostel",
            language=Language.EN,
            category_code="hostel_dining",
            description="Hostel dining water cooler pump stopped working today.",
            location="Hostel B",
            urgency=UrgencyLevel.NORMAL,
            confirmed_by_submitter=True,
        )
    )
    assert c_hostel.assigned_department_code == "hostel"
    decs = await container.policy_repository.list_decisions_for_complaint(
        c_hostel.complaint_id, limit=1
    )
    assert len(decs) == 1
    assert decs[0].selected_department is not None
    assert decs[0].selected_department.department_code == "hostel"

    c_san = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="cit-san",
            language=Language.EN,
            category_code="sanitation_drain",
            description="Open drain overflowing behind sanitation compound gate.",
            location="Ward 4",
            urgency=UrgencyLevel.HIGH,
            confirmed_by_submitter=True,
        )
    )

    await container.historical_repository.apply_historical_cases(
        [
            HistoricalCaseRecord(
                id=uuid4(),
                historical_case_id="HC-HOSTEL-1",
                category_code="hostel_dining",
                department_code="hostel",
                locality="Hostel B",
                jurisdiction="Pune",
                description="Past cooler pipe issue in hostel dining hall.",
                summary="Past cooler pipe issue.",
                reported_at=clock.now_utc() - timedelta(days=30),
                resolution_status=ResolutionStatus.RESOLVED,
                source_type="synthetic_seed",
                source_version="v1",
                content_hash=compute_content_hash("Past cooler pipe issue."),
                created_at=clock.now_utc(),
                updated_at=clock.now_utc(),
            ),
            HistoricalCaseRecord(
                id=uuid4(),
                historical_case_id="HC-SAN-1",
                category_code="sanitation_drain",
                department_code="sanitation",
                locality="Ward 4",
                jurisdiction="Pune",
                description="Past drain blockage near ward 4 entrance.",
                summary="Past drain blockage.",
                reported_at=clock.now_utc() - timedelta(days=30),
                resolution_status=ResolutionStatus.RESOLVED,
                source_type="synthetic_seed",
                source_version="v1",
                content_hash=compute_content_hash("Past drain blockage."),
                created_at=clock.now_utc(),
                updated_at=clock.now_utc(),
            ),
        ],
        strategy="overwrite",
        now=clock.now_utc(),
    )

    await container.prediction_repository.create_recommendation(
        ProactiveRecommendationRecord(
            recommendation_id=uuid4(),
            recommendation_type=RecommendationType.SLA_RISK_MONITORING,
            target_type=RecommendationTargetType.COMPLAINT,
            target_id=c_hostel.complaint_id,
            complaint_id=c_hostel.complaint_id,
            department_code="hostel",
            risk_level=RiskLevel.HIGH,
            title="Hostel older rec",
            reason="High backlog risk in hostel dining queue.",
            source_component="test",
            created_at=clock.now_utc() - timedelta(minutes=10),
            updated_at=clock.now_utc() - timedelta(minutes=10),
        )
    )
    await container.prediction_repository.create_recommendation(
        ProactiveRecommendationRecord(
            recommendation_id=uuid4(),
            recommendation_type=RecommendationType.SLA_RISK_MONITORING,
            target_type=RecommendationTargetType.COMPLAINT,
            target_id=c_san.complaint_id,
            complaint_id=c_san.complaint_id,
            department_code="sanitation",
            risk_level=RiskLevel.CRITICAL,
            title="Sanitation newer rec",
            reason="Critical overflow drain complaint requires supervisor review.",
            source_component="test",
            created_at=clock.now_utc(),
            updated_at=clock.now_utc(),
        )
    )

    await container.worker_heartbeat_repository.upsert_heartbeat(
        WorkerHeartbeatRecord(
            worker_name="default",
            status="ok",
            last_heartbeat=clock.now_utc() - timedelta(seconds=180),
            iterations=10,
            notifications_retried=0,
            recommendations_refreshed=0,
            updated_at=clock.now_utc() - timedelta(seconds=180),
        )
    )

    app = create_app(settings=settings, container=container)
    with TestClient(app) as client:
        unauth = client.get("/api/v1/staff/complaints")
        assert unauth.status_code == 401
        assert unauth.headers.get("WWW-Authenticate") == "Bearer"

        hostel_list = client.get(
            "/api/v1/staff/complaints",
            headers={"Authorization": "Bearer off-hostel"},
        )
        assert hostel_list.status_code == 200
        assert hostel_list.headers.get("Cache-Control") == "no-store"
        hostel_ids = [item["complaint_id"] for item in hostel_list.json()["items"]]
        assert c_hostel.complaint_id in hostel_ids
        assert c_san.complaint_id not in hostel_ids

        h_list = client.get(
            "/api/v1/historical/cases",
            headers={"Authorization": "Bearer off-hostel"},
        )
        assert h_list.status_code == 200
        assert h_list.headers.get("Cache-Control") == "no-store"
        assert [c["historical_case_id"] for c in h_list.json()["items"]] == ["HC-HOSTEL-1"]

        h_forbidden = client.get(
            "/api/v1/historical/cases/HC-SAN-1",
            headers={"Authorization": "Bearer off-hostel"},
        )
        assert h_forbidden.status_code == 403

        ops_sup = client.get(
            "/api/v1/ops/status",
            headers={"Authorization": "Bearer sup-hostel"},
        )
        assert ops_sup.status_code == 403

        ops_admin = client.get(
            "/api/v1/ops/status",
            headers={"Authorization": "Bearer admin"},
        )
        assert ops_admin.status_code == 200
        ops_body = ops_admin.json()
        assert ops_body["telemetry"]["worker_status"] == "stale"
        assert ops_body["telemetry"]["worker_stale"] is True

        bad_inc = client.post(
            "/api/v1/incidents",
            headers={"Authorization": "Bearer off-hostel"},
            json={
                "title": "Orphan incident",
                "category_code": "hostel_dining",
                "jurisdiction": "Pune",
            },
        )
        assert bad_inc.status_code == 403

        ok_inc = client.post(
            "/api/v1/incidents",
            headers={"Authorization": "Bearer off-hostel"},
            json={
                "title": "Hostel cooler cluster",
                "category_code": "hostel_dining",
                "jurisdiction": "Pune",
                "initial_complaint_id": c_hostel.complaint_id,
            },
        )
        assert ok_inc.status_code == 201
        inc_id = ok_inc.json()["incident_id"]

        cross_link = client.post(
            f"/api/v1/incidents/{inc_id}/complaints",
            headers={"Authorization": "Bearer off-hostel"},
            json={"complaint_id": c_san.complaint_id, "linking_reason": "cross dept"},
        )
        assert cross_link.status_code == 403

        recs_hostel = client.get(
            "/api/v1/recommendations?limit=1",
            headers={"Authorization": "Bearer off-hostel"},
        )
        assert recs_hostel.status_code == 200
        assert recs_hostel.headers.get("Cache-Control") == "no-store"
        assert len(recs_hostel.json()["items"]) == 1
        assert recs_hostel.json()["items"][0]["complaint_id"] == c_hostel.complaint_id

        sla_hostel = client.get(
            "/api/v1/analytics/sla",
            headers={"Authorization": "Bearer off-hostel"},
        )
        assert sla_hostel.status_code == 200
        assert all(
            item.get("department_code") == "hostel"
            for item in sla_hostel.json().get("items", [])
            if item.get("department_code") is not None
        )

        # C5: Production WS missing Origin header rejected with 1008
        prod_settings = _stage_c_settings(
            environment=Environment.PRODUCTION,
            debug=False,
            persistence_backend="postgres",
            database_ssl_mode="require",
            policy_default_human_review=True,
            rate_limit_enabled=True,
            cors_allowed_origins=["https://hackfusion.example"],
        )
        prod_container = make_test_container(prod_settings, clock=clock, auth_verifier=verifier)
        prod_app = create_app(settings=prod_settings, container=prod_container)
        with TestClient(prod_app) as prod_client:
            with (
                pytest.raises(starlette.websockets.WebSocketDisconnect) as ws_exc,
                prod_client.websocket_connect("/api/v1/ws/events?token=admin"),
            ):
                pass
            assert ws_exc.value.code == 1008


# --- C3: Citizen notification & realtime channel/complaint isolation ---


async def test_c3_citizen_notification_and_realtime_channel_isolation() -> None:
    clock = FixedClock()
    verifier = StubAuthVerifier(
        {
            "cit-tg": ActorContext(
                actor_id="cit-tg",
                role=Role.STUDENT,
                channel="telegram",
                channel_user_ref="cit-tg",
                scoped_complaint_id="HF-2026-23456789",
            ),
            "off-san": ActorContext(
                actor_id="OFF-SAN",
                role=Role.OFFICER,
                department_code="sanitation",
                scopes=("staff:read",),
            ),
            "off-hostel": ActorContext(
                actor_id="OFF-HOSTEL",
                role=Role.OFFICER,
                department_code="hostel",
                scopes=("staff:read",),
            ),
        }
    )
    settings = _stage_c_settings()
    container = make_test_container(settings, clock=clock, auth_verifier=verifier)
    repo = container.notification_repository

    n_tg = NotificationRecord(
        notification_id=uuid4(),
        complaint_id="HF-2026-23456789",
        recipient_channel=NotificationChannel.IN_APP,
        recipient_user_ref="cit-tg",
        event_type=NotificationEventType.COMPLAINT_REGISTERED,
        template_key="complaint_registered",
        subject="TG note",
        body="Body",
        delivery_status=NotificationDeliveryStatus.DELIVERED,
        metadata={"originating_channel": "telegram"},
        created_at=clock.now_utc(),
        updated_at=clock.now_utc(),
    )
    n_wa = NotificationRecord(
        notification_id=uuid4(),
        complaint_id="HF-2026-23456789",
        recipient_channel=NotificationChannel.IN_APP,
        recipient_user_ref="cit-tg",
        event_type=NotificationEventType.COMPLAINT_REGISTERED,
        template_key="complaint_registered",
        subject="WA note",
        body="Body",
        delivery_status=NotificationDeliveryStatus.DELIVERED,
        metadata={"originating_channel": "whatsapp"},
        created_at=clock.now_utc(),
        updated_at=clock.now_utc(),
    )
    n_null_chan = NotificationRecord(
        notification_id=uuid4(),
        complaint_id="HF-2026-23456789",
        recipient_channel=NotificationChannel.IN_APP,
        recipient_user_ref="cit-tg",
        event_type=NotificationEventType.COMPLAINT_REGISTERED,
        template_key="complaint_registered",
        subject="Null channel",
        body="Body",
        delivery_status=NotificationDeliveryStatus.DELIVERED,
        metadata={},
        created_at=clock.now_utc(),
        updated_at=clock.now_utc(),
    )
    n_queue_hostel = NotificationRecord(
        notification_id=uuid4(),
        complaint_id="HF-2026-23456789",
        recipient_channel=NotificationChannel.IN_APP,
        recipient_user_ref="officer-queue",
        event_type=NotificationEventType.COMPLAINT_REGISTERED,
        template_key="complaint_registered",
        subject="Hostel queue alert",
        body="Body",
        delivery_status=NotificationDeliveryStatus.DELIVERED,
        metadata={"department_code": "hostel"},
        created_at=clock.now_utc(),
        updated_at=clock.now_utc(),
    )
    for rec in (n_tg, n_wa, n_null_chan, n_queue_hostel):
        await repo.create(rec)

    app = create_app(settings=settings, container=container)
    with TestClient(app) as client:
        cit_res = client.get("/api/v1/notifications", headers={"Authorization": "Bearer cit-tg"})
        assert cit_res.status_code == 200
        assert [i["notification_id"] for i in cit_res.json()["items"]] == [
            str(n_tg.notification_id)
        ]

        san_res = client.get("/api/v1/notifications", headers={"Authorization": "Bearer off-san"})
        assert san_res.status_code == 200
        assert san_res.json()["items"] == []

        hostel_res = client.get(
            "/api/v1/notifications", headers={"Authorization": "Bearer off-hostel"}
        )
        assert hostel_res.status_code == 200
        assert [i["notification_id"] for i in hostel_res.json()["items"]] == [
            str(n_queue_hostel.notification_id)
        ]

    cit_tg = ActorContext(
        actor_id="cit-tg",
        role=Role.STUDENT,
        channel="telegram",
        channel_user_ref="cit-tg",
        scoped_complaint_id="HF-2026-23456789",
    )
    evt_null_comp = RealtimeEvent(
        event_id=str(uuid4()),
        sequence=1,
        event_type="complaint.created",
        timestamp=clock.now_utc(),
        complaint_id=None,
        originating_channel=Channel.TELEGRAM,
        target_actor_ids=("cit-tg",),
    )
    assert actor_can_receive_event(cit_tg, evt_null_comp) is False

    evt_wrong_chan = RealtimeEvent(
        event_id=str(uuid4()),
        sequence=2,
        event_type="complaint.created",
        timestamp=clock.now_utc(),
        complaint_id="HF-2026-23456789",
        originating_channel=Channel.WHATSAPP,
        target_actor_ids=("cit-tg",),
    )
    assert actor_can_receive_event(cit_tg, evt_wrong_chan) is False

    evt_ok = RealtimeEvent(
        event_id=str(uuid4()),
        sequence=3,
        event_type="complaint.created",
        timestamp=clock.now_utc(),
        complaint_id="HF-2026-23456789",
        originating_channel=Channel.TELEGRAM,
        target_actor_ids=("cit-tg",),
    )
    assert actor_can_receive_event(cit_tg, evt_ok) is True


# --- C4: Closed mutation & FSM transitions ---


async def test_c4_closed_complaint_rejects_notes_escalation_and_invalid_transitions() -> None:
    clock = FixedClock()
    settings = _stage_c_settings()
    container = make_test_container(settings, clock=clock)
    wf = container.complaint_workflow_service
    admin = ActorContext(actor_id="ADM-1", role=Role.ADMIN)

    c = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.WEB,
            channel_user_ref="web-1",
            language=Language.EN,
            category_code="hostel_dining",
            description="Broken dining hall fan near east entrance requires repair.",
            location="Dining Hall",
            urgency=UrgencyLevel.NORMAL,
            confirmed_by_submitter=True,
        )
    )

    # Disallow invalid transition (AWAITING_REVIEW -> REOPENED) and RESOLVED -> UNDER_REVIEW
    with pytest.raises(ConflictError):
        await wf.change_status(
            admin,
            complaint_id=c.complaint_id,
            new_status=ComplaintStatus.REOPENED,
            reason="Cannot reopen unclosed complaint",
        )

    await wf.change_status(
        admin,
        complaint_id=c.complaint_id,
        new_status=ComplaintStatus.UNDER_REVIEW,
        reason="Investigating",
    )
    # Direct RESOLVED/CLOSED without citizen confirmation must be rejected
    with pytest.raises(ConflictError):
        await wf.change_status(
            admin,
            complaint_id=c.complaint_id,
            new_status=ComplaintStatus.RESOLVED,
            reason="Direct bypass attempt",
        )
    await wf.propose_resolution(
        admin,
        complaint_id=c.complaint_id,
        resolution_summary="Dining hall fan replaced.",
    )
    citizen = ActorContext(
        actor_id="STU-CIT-1",
        role=Role.STUDENT,
        channel="web",
        channel_user_ref="web-1",
    )
    await wf.citizen_confirm_resolution(citizen, complaint_id=c.complaint_id)
    await wf.change_status(
        admin,
        complaint_id=c.complaint_id,
        new_status=ComplaintStatus.RESOLVED,
        reason="Supervisor/Admin sign-off after citizen confirmation",
    )
    with pytest.raises(ConflictError):
        await wf.change_status(
            admin,
            complaint_id=c.complaint_id,
            new_status=ComplaintStatus.UNDER_REVIEW,
            reason="Resolved complaint must be reopened first",
        )
    await wf.change_status(
        admin,
        complaint_id=c.complaint_id,
        new_status=ComplaintStatus.CLOSED,
        reason="Confirmed closed",
    )

    with pytest.raises(ConflictError):
        await wf.change_status(
            admin,
            complaint_id=c.complaint_id,
            new_status=ComplaintStatus.UNDER_REVIEW,
            reason="Cannot jump directly without reopen",
        )

    with pytest.raises(ConflictError):
        await wf.add_internal_note(admin, complaint_id=c.complaint_id, body="Late internal note")

    with pytest.raises(ConflictError):
        await wf.escalate_complaint(admin, complaint_id=c.complaint_id, reason="Late escalation")


# --- C7: WhatsApp stale webhook replay rejection ---


def test_c7_whatsapp_webhook_rejects_stale_timestamp() -> None:
    clock = FixedClock(datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC))
    settings = _stage_c_settings()
    container = make_test_container(settings, clock=clock)
    app = create_app(settings=settings, container=container)

    stale_ts = str(int((clock.now_utc() - timedelta(seconds=600)).timestamp()))
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "waba-1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messages": [
                                {
                                    "id": "wamid.stale.1",
                                    "from": "919999000111",
                                    "timestamp": stale_ts,
                                    "type": "text",
                                    "text": {"body": "/start"},
                                }
                            ]
                        },
                    }
                ],
            }
        ],
    }
    raw = json.dumps(payload).encode("utf-8")
    sig = _wa_signature("wa-app-secret-stage-c", raw)

    with TestClient(app) as client:
        res = client.post(
            "/api/v1/channels/whatsapp/webhook",
            content=raw,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
        )
        assert res.status_code == 401
        assert res.json()["code"] == "whatsapp_webhook_timestamp_expired"


# --- C8: CSV formula injection & master-data multi-primary dry-run ---


def test_c8_csv_formula_injection_checks() -> None:
    now = datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC)
    for bad in ("=CMD()", "+SUM(A1)", "-1+2", "@evil", "\t=1", "\r=1"):
        assert has_csv_formula_prefix(bad) is True
    assert has_csv_formula_prefix("Normal hostel issue") is False
    assert has_csv_formula_prefix("-42") is False

    parsed_md = parse_master_data_csvs(
        departments_csv=(
            "department_code,department_name,description,jurisdiction,taluka,is_active\n"
            "hostel,=BAD_FORMULA,Desc,Pune,,true\n"
        ),
        categories_csv=(
            "category_code,category_name,subcategory_code,subcategory_name,"
            "department_code,description,is_sensitive,requires_identity_hiding,"
            "requires_human_review,auto_resolution_allowed,default_sla_days,is_active\n"
        ),
        mappings_csv=(
            "category_code,subcategory_code,department_code,jurisdiction,taluka,"
            "priority,is_primary,is_active\n"
        ),
        source_version="v1",
        now=now,
        max_file_size=1024 * 1024,
        max_rows=100,
    )
    assert parsed_md.errors

    parsed_hist = parse_historical_csv(
        "historical_case_id,category_code,subcategory_code,department_code,locality,"
        "jurisdiction,description,summary,reported_at,resolution_status,source_type,is_synthetic\n"
        "HC-1,hostel_dining,,hostel,Ward 1,Pune,=IMPORTXML(),Summary text,"
        "2026-10-01T10:00:00Z,resolved,synthetic_seed,true\n",
        source_version="v1",
        max_file_size=1024 * 1024,
        max_rows=100,
        now=now,
    )
    assert parsed_hist.errors


async def test_c8_master_data_multi_primary_conflict_caught_on_dry_run() -> None:
    clock = FixedClock()
    settings = _stage_c_settings()
    container = make_test_container(settings, clock=clock)

    summary = await container.master_data_service.validate_or_import(
        MasterDataImportRequest(
            source_version="dry-conflict-1",
            departments_csv=(
                "department_code,department_name,description,jurisdiction,taluka,is_active\n"
                "hostel,Hostel,Desc,Pune,,true\n"
                "maintenance,Maintenance,Desc,Pune,,true\n"
            ),
            categories_csv=(
                "category_code,category_name,subcategory_code,subcategory_name,"
                "department_code,description,is_sensitive,requires_identity_hiding,"
                "requires_human_review,auto_resolution_allowed,default_sla_days,is_active\n"
                "hostel_dining,Hostel Dining,,,hostel,"
                "Desc,false,false,false,true,2,true\n"
            ),
            mappings_csv=(
                "category_code,subcategory_code,department_code,jurisdiction,taluka,"
                "priority,is_primary,is_active\n"
                "hostel_dining,,hostel,Pune,,1,true,true\n"
                "hostel_dining,,maintenance,Pune,,2,true,true\n"
            ),
            dry_run=True,
        ),
        actor_id="ADM-1",
    )
    assert summary.valid is False
    assert summary.errors


# --- C10 & C11: Telegram 64B callback, mid-flow /language, pre-JSON secret, reclaim, WA ---


def test_c10_telegram_secret_checked_before_json_parsing_and_64b_callbacks() -> None:
    settings = _stage_c_settings()
    container = make_test_container(settings)
    app = create_app(settings=settings, container=container)

    long_cat = CategoryOption(
        code="very_long_custom_municipal_water_pipeline_and_sanitation_code1",
        labels={
            Language.EN: "Long EN",
            Language.HI: "Long HI",
            Language.MR: "Long MR",
        },
    )
    markup = category_keyboard([long_cat], Language.EN)
    for row in markup:
        for btn in row:
            assert len(btn.callback_data.encode("utf-8")) <= 64
            assert btn.callback_data.startswith("cat_h:")

    with TestClient(app) as client:
        res = client.post(
            "/api/v1/channels/telegram/webhook",
            content=b"{not-valid-json",
            headers={"X-Telegram-Bot-Api-Secret-Token": "wrong-secret"},
        )
        assert res.status_code in (401, 403)


async def test_c10_telegram_mid_flow_language_and_failed_webhook_reclaim() -> None:
    clock = FixedClock()
    settings = _stage_c_settings(ai_triage_enabled=False)
    container = make_test_container(settings, clock=clock)
    repo = container.webhook_event_repository

    claimed = await repo.try_claim_event(
        WebhookEventRecord(
            channel=Channel.TELEGRAM,
            external_message_id="999001",
            event_kind="inbound_message",
            channel_user_key_masked="***5001",
            payload_hash="a" * 32,
            processing_status=WebhookProcessingStatus.RECEIVED,
            received_at=clock.now_utc(),
        )
    )
    assert claimed is True
    await repo.update_status(
        channel=Channel.TELEGRAM,
        external_message_id="999001",
        event_kind="inbound_message",
        status=WebhookProcessingStatus.FAILED,
        error_code="transient",
        processed_at=clock.now_utc(),
    )
    reclaimed = await repo.try_claim_event(
        WebhookEventRecord(
            channel=Channel.TELEGRAM,
            external_message_id="999001",
            event_kind="inbound_message",
            channel_user_key_masked="***5001",
            payload_hash="a" * 32,
            processing_status=WebhookProcessingStatus.RECEIVED,
            received_at=clock.now_utc(),
        )
    )
    assert reclaimed is True

    assert container.telegram_handler is not None
    await container.telegram_handler.handle_event(
        IncomingTelegramEvent(
            user_key="5001",
            chat_id="5001",
            event_type=IncomingTelegramEventType.COMMAND,
            command="start",
        )
    )
    await container.telegram_handler.handle_event(
        IncomingTelegramEvent(
            user_key="5001",
            chat_id="5001",
            event_type=IncomingTelegramEventType.CALLBACK,
            callback_data="lang:en",
        )
    )
    await container.telegram_handler.handle_event(
        IncomingTelegramEvent(
            user_key="5001",
            chat_id="5001",
            event_type=IncomingTelegramEventType.TEXT,
            text="Water leakage inside Hostel Block D corridor causing slip hazard.",
        )
    )
    await container.telegram_handler.handle_event(
        IncomingTelegramEvent(
            user_key="5001",
            chat_id="5001",
            event_type=IncomingTelegramEventType.CALLBACK,
            callback_data="cat:hostel_dining",
        )
    )
    await container.telegram_handler.handle_event(
        IncomingTelegramEvent(
            user_key="5001",
            chat_id="5001",
            event_type=IncomingTelegramEventType.TEXT,
            text="Hostel Block D",
        )
    )
    await container.telegram_handler.handle_event(
        IncomingTelegramEvent(
            user_key="5001",
            chat_id="5001",
            event_type=IncomingTelegramEventType.CALLBACK,
            callback_data="urg:high",
        )
    )
    draft_en = await container.conversation_store.get("5001")
    assert draft_en is not None
    assert draft_en.state.value == "confirmation", f"unexpected draft={draft_en}"
    en_label = draft_en.category_label
    resp = await container.telegram_handler.handle_event(
        IncomingTelegramEvent(
            user_key="5001",
            chat_id="5001",
            event_type=IncomingTelegramEventType.COMMAND,
            command="language",
            command_args="hi",
        )
    )
    assert len(resp) >= 1
    assert any(action.keyboard is not None for action in resp)
    draft = await container.conversation_store.get("5001")
    assert draft is not None
    assert draft.language == Language.HI
    assert draft.category_code == "hostel_dining"
    assert draft.category_label is not None and draft.category_label != en_label


async def test_c11_whatsapp_language_and_unknown_command() -> None:
    clock = FixedClock()
    settings = _stage_c_settings()
    container = make_test_container(settings, clock=clock)
    wa = container.whatsapp_handler
    assert wa is not None

    unk = await wa.handle_message(
        NormalizedChannelMessage(
            channel=Channel.WHATSAPP,
            channel_user_ref="919900112233",
            external_message_id="w1",
            conversation_reference="919900112233",
            event_kind=NormalizedMessageKind.COMMAND,
            original_message="/unknowncmd",
            command="unknowncmd",
            submission_timestamp=clock.now_utc(),
        )
    )
    assert any(
        "Unrecognized" in msg.text or "/help" in msg.text or "/new" in msg.text for msg in unk
    )

    lang_set = await wa.handle_message(
        NormalizedChannelMessage(
            channel=Channel.WHATSAPP,
            channel_user_ref="919900112233",
            external_message_id="w2",
            conversation_reference="919900112233",
            event_kind=NormalizedMessageKind.COMMAND,
            original_message="/language hi",
            command="language",
            command_args="hi",
            submission_timestamp=clock.now_utc(),
        )
    )
    assert lang_set


# --- C13 & C14: Worker monotonic counter, backoff, post-commit after_commit & lock safety ---


async def test_c13_c14_worker_monotonic_iterations_backoff_and_after_commit() -> None:
    clock = FixedClock()
    settings = _stage_c_settings()
    container = make_test_container(settings, clock=clock)
    repo = container.notification_repository

    async def _always_fail_tg(_ref: str, _body: str) -> str:
        raise RuntimeError("tg down")

    container.notification_service._senders[NotificationChannel.TELEGRAM] = (
        TelegramNotificationSender(dispatcher=_always_fail_tg)
    )

    recs = await container.notification_service.notify_event(
        event_type=NotificationEventType.COMPLAINT_REGISTERED,
        recipient_user_ref="cit-201",
        originating_channel=Channel.TELEGRAM,
        complaint_id="HF-2026-2345678A",
        department_code="hostel",
    )
    tg_rec = next(r for r in recs if r.recipient_channel == NotificationChannel.TELEGRAM)
    assert tg_rec.delivery_status == NotificationDeliveryStatus.FAILED
    assert tg_rec.next_retry_at == clock.now_utc()

    retried = await container.notification_service.retry_pending_notifications()
    assert retried == 0
    after_retry = await repo.get_by_id(tg_rec.notification_id)
    assert after_retry is not None
    assert after_retry.attempt_count == 2
    assert after_retry.next_retry_at == clock.now_utc() + timedelta(seconds=30)

    await run_worker_iteration(container)
    await run_worker_iteration(container)
    hb = await container.worker_heartbeat_repository.get_latest("default")
    assert hb is not None
    assert hb.iterations == 2

    container2 = make_test_container(settings, clock=clock)
    assert isinstance(container.worker_heartbeat_repository, InMemoryWorkerHeartbeatRepository)
    assert isinstance(container2.worker_heartbeat_repository, InMemoryWorkerHeartbeatRepository)
    container2.worker_heartbeat_repository._heartbeats.update(
        container.worker_heartbeat_repository._heartbeats
    )
    await run_worker_iteration(container2)
    hb2 = await container2.worker_heartbeat_repository.get_latest("default")
    assert hb2 is not None
    assert hb2.iterations == 3

    fired: list[str] = []
    async with container.transaction_manager.transaction():
        container.transaction_manager.after_commit(lambda: _append_async(fired, "ok"))
        assert fired == []
    assert fired == ["ok"]

    with pytest.raises(RuntimeError):
        async with container.transaction_manager.transaction():
            container.transaction_manager.after_commit(lambda: _append_async(fired, "bad"))
            raise RuntimeError("boom")
    assert fired == ["ok"]


async def _append_async(target: list[str], value: str) -> None:
    await asyncio.sleep(0)
    target.append(value)
