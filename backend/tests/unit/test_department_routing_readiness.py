"""Verification tests for Task 2: Department routing readiness across Telegram & Web."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.security import ActorContext
from app.main import create_app
from app.models.enums import Channel, Language, Role, UrgencyLevel
from tests.conftest import StubAuthVerifier, make_test_container

pytestmark = pytest.mark.unit


async def test_telegram_and_web_share_authoritative_routing_and_queue_isolation() -> None:
    settings = Settings.for_testing()
    verifier = StubAuthVerifier(
        {
            "admin-tok": ActorContext(
                actor_id="ADM-1",
                role=Role.ADMIN,
                scopes=("staff:read", "staff:write", "ops:read"),
            ),
            "web-cit": ActorContext(
                actor_id="STU-WEB",
                role=Role.STUDENT,
                channel="web",
                channel_user_ref="STU-WEB",
            ),
            "off-hostel": ActorContext(
                actor_id="OFF-HOSTEL",
                role=Role.OFFICER,
                department_code="hostel_ops",
                scopes=("staff:read", "staff:write"),
            ),
            "off-maint": ActorContext(
                actor_id="OFF-MAINT",
                role=Role.OFFICER,
                department_code="campus_maint",
                scopes=("staff:read", "staff:write"),
            ),
        }
    )
    container = make_test_container(settings, auth_verifier=verifier)
    app = create_app(settings=settings, container=container)

    with TestClient(app) as client:
        admin_h = {"Authorization": "Bearer admin-tok"}
        web_h = {"Authorization": "Bearer web-cit"}
        hostel_h = {"Authorization": "Bearer off-hostel"}
        maint_h = {"Authorization": "Bearer off-maint"}

        # 1. With NO master-data mappings imported:
        #    Both Telegram & Web register into awaiting_review with assigned_department_code=None
        tg_unmapped = await container.intake_service.submit_confirmed_complaint(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="9001",
            language=Language.EN,
            category_code="hostel_dining",
            description="Water cooler leaking in Block C.",
            location="Hostel Block C",
            urgency=UrgencyLevel.NORMAL,
        )
        assert tg_unmapped.assigned_department_code is None
        assert tg_unmapped.status.value == "awaiting_review"

        web_unmapped_res = client.post(
            "/api/v1/complaints",
            headers=web_h,
            json={
                "originating_channel": "web",
                "channel_user_ref": "STU-WEB",
                "language": "en",
                "category_code": "facilities_maintenance",
                "description": "Broken AC unit in Seminar Hall 2.",
                "location": "Seminar Hall 2",
                "urgency": "normal",
                "confirmed_by_submitter": True,
            },
        )
        assert web_unmapped_res.status_code == 201
        web_unmapped_id = web_unmapped_res.json()["complaint_id"]
        web_rec = await container.complaint_repository.get_by_id(web_unmapped_id)
        assert web_rec is not None
        assert web_rec.assigned_department_code is None

        # Admin sees both unmapped complaints in pending-routing queue; scoped officers do not
        admin_queue = client.get("/api/v1/staff/complaints", headers=admin_h).json()["items"]
        admin_ids = {i["complaint_id"] for i in admin_queue}
        assert tg_unmapped.complaint_id in admin_ids
        assert web_unmapped_id in admin_ids
        assert client.get("/api/v1/staff/complaints", headers=hostel_h).json()["items"] == []

        # 2. Import authoritative departments, categories, and mappings via Admin CSV API
        import_res = client.post(
            "/api/v1/admin/master-data/import",
            headers=admin_h,
            json={
                "source_version": "test-routing-v1",
                "update_strategy": "overwrite",
                "departments_csv": (
                    "department_code,department_name,jurisdiction,is_active\n"
                    "hostel_ops,Hostel Operations,campus,true\n"
                    "campus_maint,Campus Maintenance,campus,true\n"
                ),
                "categories_csv": (
                    "category_code,category_name,subcategory_code,subcategory_name,"
                    "department_code,is_sensitive,requires_identity_hiding,"
                    "requires_human_review,auto_resolution_allowed,default_sla_days,is_active\n"
                    "hostel_dining,Hostel & Dining,,,hostel_ops,false,false,false,false,2,true\n"
                    "facilities_maintenance,Facilities & Maintenance,,,campus_maint,"
                    "false,false,false,false,3,true\n"
                ),
                "mappings_csv": (
                    "category_code,department_code,priority,is_primary,is_active\n"
                    "hostel_dining,hostel_ops,1,true,true\n"
                    "facilities_maintenance,campus_maint,1,true,true\n"
                ),
            },
        )
        assert import_res.status_code == 200
        assert import_res.json()["valid"] is True

        # 3. After mappings exist, Telegram & Web route into exact authorized officer queues
        tg_mapped = await container.intake_service.submit_confirmed_complaint(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="9002",
            language=Language.EN,
            category_code="hostel_dining",
            description="Dining hall hot water dispenser out of order.",
            location="Main Mess",
            urgency=UrgencyLevel.NORMAL,
        )
        tg_detail = client.get(
            f"/api/v1/staff/complaints/{tg_mapped.complaint_id}", headers=hostel_h
        )
        assert tg_detail.status_code == 200
        assert (
            client.get(
                f"/api/v1/staff/complaints/{tg_mapped.complaint_id}", headers=maint_h
            ).status_code
            == 403
        )

        web_mapped_res = client.post(
            "/api/v1/complaints",
            headers=web_h,
            json={
                "originating_channel": "web",
                "channel_user_ref": "STU-WEB",
                "language": "en",
                "category_code": "facilities_maintenance",
                "description": "Main gate floodlight not working.",
                "location": "Main Gate",
                "urgency": "normal",
                "confirmed_by_submitter": True,
            },
        )
        assert web_mapped_res.status_code == 201
        web_mapped_id = web_mapped_res.json()["complaint_id"]
        web_detail = client.get(
            f"/api/v1/staff/complaints/{web_mapped_id}", headers=maint_h
        )
        assert web_detail.status_code == 200
        assert (
            client.get(
                f"/api/v1/staff/complaints/{web_mapped_id}", headers=hostel_h
            ).status_code
            == 403
        )

        hostel_ids = {
            i["complaint_id"]
            for i in client.get("/api/v1/staff/complaints", headers=hostel_h).json()["items"]
        }
        maint_ids = {
            i["complaint_id"]
            for i in client.get("/api/v1/staff/complaints", headers=maint_h).json()["items"]
        }
        assert tg_mapped.complaint_id in hostel_ids
        assert web_mapped_id not in hostel_ids
        assert web_mapped_id in maint_ids
        assert tg_mapped.complaint_id not in maint_ids
