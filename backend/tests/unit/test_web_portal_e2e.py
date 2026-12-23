"""Automated E2E verification tests for Web Portal submission and dashboard visibility."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import Settings
from app.main import create_app
from app.models.enums import Language
from tests.conftest import make_test_container

pytestmark = pytest.mark.unit


def _web_settings() -> Settings:
    return Settings.for_testing().model_copy(
        update={
            "auth_demo_accounts_enabled": True,
            "auth_demo_password": SecretStr("test-demo-password-123"),
            "auth_signing_secret": SecretStr("test-signing-secret-at-least-32-chars!!"),
        }
    )


async def test_web_portal_full_submission_validation_idempotency_and_dashboard_e2e() -> None:
    settings = _web_settings()
    container = make_test_container(settings)
    app = create_app(settings=settings, container=container)

    with TestClient(app) as client:
        # 1. Citizen/student web login & staff login
        stu_login = client.post(
            "/api/v1/auth/login",
            json={"username": "student", "password": "test-demo-password-123"},
        )
        assert stu_login.status_code == 200
        stu_data = stu_login.json()
        assert stu_data["role"] == "student"
        stu_h = {"Authorization": f"Bearer {stu_data['access_token']}"}
        stu_actor = stu_data["actor_id"]

        adm_login = client.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": "test-demo-password-123"},
        )
        assert adm_login.status_code == 200
        adm_h = {"Authorization": f"Bearer {adm_login.json()['access_token']}"}

        # 2. Validation failures: unauthenticated, missing fields, extremely long, unconfirmed
        assert client.post("/api/v1/complaints", json={}).status_code == 401
        assert (
            client.post(
                "/api/v1/complaints",
                headers=stu_h,
                json={
                    "originating_channel": "web",
                    "channel_user_ref": stu_actor,
                    "language": "en",
                    "category_code": "academic_support",
                    "description": "Short",
                    "location": "A",
                    "urgency": "normal",
                    "confirmed_by_submitter": True,
                },
            ).status_code
            in {400, 422}
        )
        assert (
            client.post(
                "/api/v1/complaints",
                headers=stu_h,
                json={
                    "originating_channel": "web",
                    "channel_user_ref": stu_actor,
                    "language": "en",
                    "category_code": "academic_support",
                    "description": "x" * 5100,
                    "location": "Academic Block",
                    "urgency": "normal",
                    "confirmed_by_submitter": True,
                },
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/complaints",
                headers=stu_h,
                json={
                    "originating_channel": "web",
                    "channel_user_ref": stu_actor,
                    "language": "en",
                    "category_code": "academic_support",
                    "description": "Unconfirmed grievance submission test.",
                    "location": "Academic Block",
                    "urgency": "normal",
                    "confirmed_by_submitter": False,
                },
            ).status_code
            == 422
        )

        # 3. AI-assisted draft check + Normal submission with academic_support & idempotency
        triage = client.post(
            "/api/v1/ai/triage",
            headers=stu_h,
            json={
                "message": "Lab projector in Room 302 has been broken for 3 days.",
                "language_hint": "en",
                "known_location": "Academic Block B, Room 302",
            },
        )
        assert triage.status_code == 200
        exec_id = triage.json()["execution_id"]

        payload = {
            "originating_channel": "web",
            "channel_user_ref": stu_actor,
            "language": "en",
            "category_code": "academic_support",
            "description": "Lab projector in Room 302 has been broken for 3 days.",
            "location": "Academic Block B, Room 302",
            "urgency": "high",
            "confirmed_by_submitter": True,
            "idempotency_key": "web-idem-key-1",
            "ai_decision_id": exec_id,
        }
        res1 = client.post("/api/v1/complaints", headers=stu_h, json=payload)
        assert res1.status_code == 201
        cid1 = res1.json()["complaint_id"]
        assert res1.json()["status"] == "awaiting_review"
        assert res1.json()["category_code"] == "academic_support"

        # Double-click / retry with same idempotency_key returns the exact same complaint_id
        res2 = client.post("/api/v1/complaints", headers=stu_h, json=payload)
        assert res2.status_code == 201
        assert res2.json()["complaint_id"] == cid1

        # 4. Multilingual submission (Hindi)
        hi_res = client.post(
            "/api/v1/complaints",
            headers=stu_h,
            json={
                "originating_channel": "web",
                "channel_user_ref": stu_actor,
                "language": Language.HI.value,
                "category_code": "facilities_maintenance",
                "description": "मुख्य पुस्तकालय की दूसरी मंजिल पर पानी की सुविधा बंद है।",
                "location": "Central Library Floor 2",
                "urgency": "normal",
                "confirmed_by_submitter": True,
                "idempotency_key": "web-idem-key-hi",
            },
        )
        assert hi_res.status_code == 201
        cid_hi = hi_res.json()["complaint_id"]

        # 5. Citizen tracker & Staff dashboard visibility + unauthorized isolation
        cit_list = client.get("/api/v1/citizen/complaints", headers=stu_h)
        assert cit_list.status_code == 200
        cit_ids = {item["complaint_id"] for item in cit_list.json()["items"]}
        assert {cid1, cid_hi}.issubset(cit_ids)

        assert client.get("/api/v1/staff/complaints", headers=stu_h).status_code == 403

        staff_list = client.get("/api/v1/staff/complaints", headers=adm_h)
        assert staff_list.status_code == 200
        staff_ids = {item["complaint_id"] for item in staff_list.json()["items"]}
        assert {cid1, cid_hi}.issubset(staff_ids)

        detail = client.get(f"/api/v1/staff/complaints/{cid1}", headers=adm_h)
        assert detail.status_code == 200
        assert detail.json()["complaint_id"] == cid1
        assert detail.json()["status"] == "awaiting_review"

    # 6. App restart simulation sharing the same persistent container: records remain retrievable
    restarted_app = create_app(settings=settings, container=container)
    with TestClient(restarted_app) as client2:
        after_restart = client2.get(f"/api/v1/staff/complaints/{cid1}", headers=adm_h)
        assert after_restart.status_code == 200
        assert after_restart.json()["complaint_id"] == cid1


async def test_web_portal_persists_complaint_even_if_ai_triage_fails() -> None:
    settings = _web_settings()
    container = make_test_container(settings)

    class _BrokenLLM:
        async def generate_structured(self, *args: object, **kwargs: object) -> object:
            raise RuntimeError("Simulated AI provider outage")

    object.__setattr__(container.ai_triage_service, "_llm_provider", _BrokenLLM())
    app = create_app(settings=settings, container=container)

    with TestClient(app) as client:
        stu_login = client.post(
            "/api/v1/auth/login",
            json={"username": "student", "password": "test-demo-password-123"},
        )
        assert stu_login.status_code == 200
        stu_h = {"Authorization": f"Bearer {stu_login.json()['access_token']}"}
        stu_actor = stu_login.json()["actor_id"]

        # Even if /ai/triage fails or degrades, complaint submission still persists cleanly
        triage = client.post(
            "/api/v1/ai/triage",
            headers=stu_h,
            json={
                "message": "Water pipe burst outside Hostel Block A.",
                "language_hint": "en",
            },
        )
        assert triage.status_code in {200, 502, 503}

        sub = client.post(
            "/api/v1/complaints",
            headers=stu_h,
            json={
                "originating_channel": "web",
                "channel_user_ref": stu_actor,
                "language": "en",
                "category_code": "hostel_dining",
                "description": "Water pipe burst outside Hostel Block A.",
                "location": "Hostel Block A",
                "urgency": "high",
                "confirmed_by_submitter": True,
                "idempotency_key": "web-ai-outage-1",
            },
        )
        assert sub.status_code == 201
        cid = sub.json()["complaint_id"]
        assert sub.json()["status"] == "awaiting_review"

        cit_detail = client.get(f"/api/v1/citizen/complaints/{cid}", headers=stu_h)
        assert cit_detail.status_code == 200
        assert cit_detail.json()["complaint_id"] == cid
