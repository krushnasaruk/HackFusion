"""End-to-end tests for unified Telegram-to-Web department grievance management."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.channels.telegram.handlers import OutgoingTelegramAction
from app.core.config import Settings
from app.core.security import create_signed_token
from app.main import create_app
from app.models.enums import Environment, Role
from app.schemas.master_data import MasterDataImportRequest
from tests.conftest import make_test_container

pytestmark = pytest.mark.unit


def _demo_settings() -> Settings:
    return Settings.for_testing().model_copy(
        update={
            "auth_demo_accounts_enabled": True,
            "auth_demo_password": SecretStr("demo-secret-pass-123"),
            "auth_signing_secret": SecretStr("test-signing-secret-at-least-32-chars!!"),
            "telegram_bot_token": SecretStr("123456:TEST-BOT-TOKEN"),
            "telegram_webhook_secret": SecretStr("tg-webhook-secret-token"),
        }
    )


def _tg_msg(update_id: int, *, user_id: int, chat_id: int, text: str) -> dict[str, object]:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "from": {"id": user_id, "is_bot": False, "first_name": "Citizen"},
            "chat": {"id": chat_id, "type": "private"},
            "date": 1_765_000_000 + update_id,
            "text": text,
        },
    }


def _tg_cb(update_id: int, *, user_id: int, chat_id: int, data: str) -> dict[str, object]:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cb-{update_id}",
            "chat_instance": "1",
            "from": {"id": user_id, "is_bot": False, "first_name": "Citizen"},
            "message": {
                "message_id": update_id,
                "date": 1_765_000_000 + update_id,
                "chat": {"id": chat_id, "type": "private"},
            },
            "data": data,
        },
    }


class _RecordingTelegramSender:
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


async def test_telegram_to_two_departments_dashboard_and_full_lifecycle_e2e() -> None:
    settings = _demo_settings()
    container = make_test_container(settings)
    await container.master_data_service.validate_or_import(
        MasterDataImportRequest(
            source_version="e2e-tg-web-v1",
            dry_run=False,
            departments_csv=(
                "department_code,department_name,jurisdiction,is_active\n"
                "hostel_ops,Hostel Operations,campus,true\n"
                "it_infra,IT & Network Services,campus,true\n"
            ),
            categories_csv=(
                "category_code,category_name,subcategory_code,subcategory_name,"
                "department_code,is_sensitive,requires_identity_hiding,"
                "requires_human_review,auto_resolution_allowed,default_sla_days,is_active\n"
                "hostel_dining,Hostel & Dining,,,hostel_ops,false,false,false,false,2,true\n"
                "academic_support,Academic & Classes,,,it_infra,false,false,false,false,3,true\n"
                "other_general,Other / General,,,hostel_ops,false,false,true,false,3,true\n"
            ),
            mappings_csv=(
                "category_code,department_code,priority,is_primary,is_active\n"
                "hostel_dining,hostel_ops,1,true,true\n"
                "academic_support,it_infra,1,true,true\n"
            ),
        ),
        actor_id="ADM-SEED",
    )

    sender = _RecordingTelegramSender()
    object.__setattr__(container.telegram_adapter, "_reply_sender", sender)
    app = create_app(settings=settings, container=container)
    tg_headers = {"X-Telegram-Bot-Api-Secret-Token": "tg-webhook-secret-token"}

    with TestClient(app) as client:
        # 1. Citizen A submits Hostel complaint via real Telegram webhook route
        for upd in (
            _tg_msg(1, user_id=5001, chat_id=5001, text="/start"),
            _tg_cb(2, user_id=5001, chat_id=5001, data="lang:en"),
            _tg_msg(
                3,
                user_id=5001,
                chat_id=5001,
                text="Hot water geyser in Hostel Block B is tripping breaker.",
            ),
            _tg_cb(4, user_id=5001, chat_id=5001, data="cat:hostel_dining"),
            _tg_msg(5, user_id=5001, chat_id=5001, text="Hostel Block B Floor 2"),
            _tg_cb(6, user_id=5001, chat_id=5001, data="urg:high"),
            _tg_cb(7, user_id=5001, chat_id=5001, data="action:confirm"),
        ):
            r = client.post("/api/v1/channels/telegram/webhook", headers=tg_headers, json=upd)
            assert r.status_code == 200

        # Duplicate update_id=7 must be idempotent
        dup = client.post(
            "/api/v1/channels/telegram/webhook",
            headers=tg_headers,
            json=_tg_cb(7, user_id=5001, chat_id=5001, data="action:confirm"),
        )
        assert dup.status_code == 200

        # 2. Citizen B submits Academic/IT complaint via Telegram webhook route
        for upd in (
            _tg_msg(11, user_id=5002, chat_id=5002, text="/start"),
            _tg_cb(12, user_id=5002, chat_id=5002, data="lang:en"),
            _tg_msg(
                13,
                user_id=5002,
                chat_id=5002,
                text="Lecture Hall 4 WiFi router and projector link offline.",
            ),
            _tg_cb(14, user_id=5002, chat_id=5002, data="cat:academic_support"),
            _tg_msg(15, user_id=5002, chat_id=5002, text="Lecture Hall 4"),
            _tg_cb(16, user_id=5002, chat_id=5002, data="urg:normal"),
            _tg_cb(17, user_id=5002, chat_id=5002, data="action:confirm"),
        ):
            r = client.post("/api/v1/channels/telegram/webhook", headers=tg_headers, json=upd)
            assert r.status_code == 200

        # 3. Demo mode department login for hostel_ops & it_infra
        meta = client.get("/api/v1/meta")
        assert meta.status_code == 200
        assert meta.json()["demo_mode_available"] is True

        hostel_tok = client.post(
            "/api/v1/auth/demo-department",
            json={"role": "officer", "department_code": "hostel_ops"},
        ).json()["access_token"]
        hostel_sup_tok = client.post(
            "/api/v1/auth/demo-department",
            json={"role": "supervisor", "department_code": "hostel_ops"},
        ).json()["access_token"]
        it_tok = client.post(
            "/api/v1/auth/demo-department",
            json={"role": "officer", "department_code": "it_infra"},
        ).json()["access_token"]

        hostel_h = {"Authorization": f"Bearer {hostel_tok}"}
        hostel_sup_h = {"Authorization": f"Bearer {hostel_sup_tok}"}
        it_h = {"Authorization": f"Bearer {it_tok}"}

        # 4. Verify strict department queue isolation
        hostel_items = client.get("/api/v1/staff/complaints", headers=hostel_h).json()["items"]
        it_items = client.get("/api/v1/staff/complaints", headers=it_h).json()["items"]
        assert len(hostel_items) == 1
        assert len(it_items) == 1
        cid_hostel = hostel_items[0]["complaint_id"]
        cid_it = it_items[0]["complaint_id"]
        assert hostel_items[0]["assigned_department_code"] == "hostel_ops"
        assert hostel_items[0]["originating_channel"] == "telegram"
        assert it_items[0]["assigned_department_code"] == "it_infra"

        # Unauthorized cross-department access -> 403
        assert (
            client.get(f"/api/v1/staff/complaints/{cid_it}", headers=hostel_h).status_code
            == 403
        )

        # 5. Staff actions: under_review -> internal note -> propose resolution
        assert (
            client.post(
                f"/api/v1/complaints/{cid_hostel}/status",
                headers=hostel_h,
                json={"status": "under_review", "reason": "Acknowledged by hostel officer."},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/complaints/{cid_hostel}/notes",
                headers=hostel_h,
                json={"body": "Dispatched electrician to Block B Floor 2."},
            ).status_code
            == 201
        )
        assert (
            client.post(
                f"/api/v1/complaints/{cid_hostel}/propose-resolution",
                headers=hostel_h,
                json={"resolution_summary": "Replaced tripped MCB and tested geyser load."},
            ).status_code
            == 200
        )

        # Invalid status transition (direct closed before citizen confirm) -> 409
        assert (
            client.post(
                f"/api/v1/complaints/{cid_hostel}/status",
                headers=hostel_sup_h,
                json={"status": "closed", "reason": "Premature close attempt"},
            ).status_code
            == 409
        )

        # Citizen confirms -> supervisor closes
        cit_tok = create_signed_token(
            actor_id="5001",
            role=Role.STUDENT,
            signing_secret="test-signing-secret-at-least-32-chars!!",
            issuer=settings.auth_issuer,
            ttl_seconds=600,
            now=datetime.now(UTC),
            channel="telegram",
            channel_user_ref="5001",
        )
        conf = client.post(
            f"/api/v1/citizen/complaints/{cid_hostel}/resolution/confirm",
            headers={"Authorization": f"Bearer {cit_tok}"},
        )
        assert conf.status_code == 200
        if conf.json()["status"] == "under_review":
            assert (
                client.post(
                    f"/api/v1/complaints/{cid_hostel}/status",
                    headers=hostel_sup_h,
                    json={"status": "resolved", "reason": "Supervisor sign-off."},
                ).status_code
                == 200
            )
        closed = client.post(
            f"/api/v1/complaints/{cid_hostel}/status",
            headers=hostel_sup_h,
            json={"status": "closed", "reason": "Verified and closed."},
        )
        assert closed.status_code == 200
        assert closed.json()["status"] == "closed"

        # 6. Verify complete audit trail & dashboard detail reflect persisted state
        detail = client.get(f"/api/v1/staff/complaints/{cid_hostel}", headers=hostel_h).json()
        assert detail["status"] == "closed"
        actions = [a["action"] for a in detail["audit_entries"]]
        assert "complaint_submitted" in actions
        assert "complaint_status_updated" in actions
        assert "internal_note_added" in actions
        assert "resolution_proposed" in actions
        assert "resolution_confirmed" in actions


async def test_demo_department_endpoint_fails_closed_when_disabled() -> None:
    settings = Settings.for_testing().model_copy(
        update={
            "environment": Environment.STAGING,
            "auth_demo_accounts_enabled": False,
            "auth_signing_secret": SecretStr("test-signing-secret-at-least-32-chars!!"),
        }
    )
    container = make_test_container(settings)
    app = create_app(settings=settings, container=container)
    with TestClient(app) as client:
        assert client.get("/api/v1/meta").json()["demo_mode_available"] is False
        assert (
            client.post(
                "/api/v1/auth/demo-department",
                json={"role": "officer", "department_code": "hostel_ops"},
            ).status_code
            == 401
        )
