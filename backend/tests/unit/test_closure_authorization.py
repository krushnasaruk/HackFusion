"""Regression tests for Task 1: Complaint closure authorization and citizen confirmation."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.errors import AuthorizationError, ConflictError
from app.core.security import ActorContext
from app.main import create_app
from app.models.enums import ActorType, ComplaintStatus, Role
from app.models.master_data import (
    CategoryDepartmentMappingRecord,
    DepartmentRecord,
    GrievanceCategoryRecord,
)
from tests.conftest import StubAuthVerifier, make_test_container

pytestmark = pytest.mark.unit


async def test_closure_authorization_and_citizen_confirmation_lifecycle() -> None:
    settings = Settings.for_testing()
    verifier = StubAuthVerifier(
        {
            "cit-owner": ActorContext(
                actor_id="STU-OWNER",
                role=Role.STUDENT,
                channel="web",
                channel_user_ref="STU-OWNER",
            ),
            "cit-other": ActorContext(
                actor_id="STU-OTHER",
                role=Role.STUDENT,
                channel="web",
                channel_user_ref="STU-OTHER",
            ),
            "officer-tok": ActorContext(
                actor_id="OFF-1",
                role=Role.OFFICER,
                scopes=("staff:read", "staff:write"),
            ),
            "sup-tok": ActorContext(
                actor_id="SUP-1",
                role=Role.SUPERVISOR,
                scopes=("staff:read", "staff:write"),
            ),
            "admin-tok": ActorContext(
                actor_id="ADM-1",
                role=Role.ADMIN,
                scopes=("staff:read", "staff:write", "ops:read"),
            ),
            "ai-tok": ActorContext(
                actor_id="AI-TRIAGE",
                role=Role.AI_SYSTEM,
            ),
        }
    )
    container = make_test_container(settings, auth_verifier=verifier)
    now = datetime.now(UTC)
    assert container.master_data_repository is not None
    dept_id = uuid4()
    cat_id = uuid4()
    await container.master_data_repository.apply_import_batch(
        departments=[
            DepartmentRecord(
                id=dept_id,
                department_code="facilities",
                department_name="Facilities & Maintenance",
                jurisdiction="campus",
                is_active=True,
                source_version="test-v1",
                created_at=now,
                updated_at=now,
            )
        ],
        categories=[
            GrievanceCategoryRecord(
                id=cat_id,
                category_code="facilities_maintenance",
                category_name="Facilities & Maintenance",
                is_sensitive=False,
                requires_identity_hiding=False,
                requires_human_review=False,
                auto_resolution_allowed=False,
                default_sla_days=3,
                is_active=True,
                source_version="test-v1",
                created_at=now,
                updated_at=now,
            )
        ],
        mappings=[
            CategoryDepartmentMappingRecord(
                id=uuid4(),
                category_id=cat_id,
                department_id=dept_id,
                category_code="facilities_maintenance",
                department_code="facilities",
                priority=1,
                is_primary=True,
                is_active=True,
                source_version="test-v1",
                created_at=now,
                updated_at=now,
            )
        ],
        update_strategy="overwrite",
        now=now,
    )
    app = create_app(settings=settings, container=container)

    with TestClient(app) as client:
        owner_h = {"Authorization": "Bearer cit-owner"}
        other_h = {"Authorization": "Bearer cit-other"}
        off_h = {"Authorization": "Bearer officer-tok"}
        sup_h = {"Authorization": "Bearer sup-tok"}
        adm_h = {"Authorization": "Bearer admin-tok"}

        # 1. Submit a normal complaint
        sub = client.post(
            "/api/v1/complaints",
            headers=owner_h,
            json={
                "originating_channel": "web",
                "channel_user_ref": "STU-OWNER",
                "language": "en",
                "category_code": "facilities_maintenance",
                "description": "Corridor light flickering on Floor 2.",
                "location": "Academic Block A",
                "urgency": "normal",
                "confirmed_by_submitter": True,
            },
        )
        assert sub.status_code == 201
        cid = sub.json()["complaint_id"]

        # 2. Officer direct RESOLVED/CLOSED on human-review complaint -> 403;
        #    Supervisor direct RESOLVED/CLOSED without citizen confirm -> 409
        assert (
            client.post(
                f"/api/v1/complaints/{cid}/status",
                headers=off_h,
                json={"status": "resolved", "reason": "Direct resolve bypass"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/complaints/{cid}/status",
                headers=off_h,
                json={"status": "closed", "reason": "Direct close bypass"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/complaints/{cid}/status",
                headers=sup_h,
                json={"status": "resolved", "reason": "Supervisor resolve bypass"},
            ).status_code
            == 409
        )

        # 3. Officer moves to UNDER_REVIEW, still cannot direct-resolve/close
        assert (
            client.post(
                f"/api/v1/complaints/{cid}/status",
                headers=off_h,
                json={"status": "under_review", "reason": "Inspecting"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/complaints/{cid}/status",
                headers=adm_h,
                json={"status": "closed", "reason": "Admin bypass attempt"},
            ).status_code
            == 409
        )

        # 4. Alternate service path: ComplaintService.update_status direct RESOLVED/CLOSED blocked
        with pytest.raises(AuthorizationError):
            await container.complaint_service.update_status(
                complaint_id=cid,
                new_status=ComplaintStatus.RESOLVED,
                actor_id="OFF-1",
                actor_type=ActorType.USER,
                reason="Direct service bypass",
            )
        with pytest.raises(ConflictError):
            await container.complaint_service.update_status(
                complaint_id=cid,
                new_status=ComplaintStatus.CLOSED,
                actor_id="SYSTEM",
                actor_type=ActorType.SYSTEM,
                reason="Direct service close bypass",
            )

        # 5. Officer proposes resolution -> enters RESOLUTION_PROPOSED
        prop = client.post(
            f"/api/v1/complaints/{cid}/propose-resolution",
            headers=off_h,
            json={"resolution_summary": "Replaced faulty corridor ballast."},
        )
        assert prop.status_code == 200
        assert prop.json()["status"] == "resolution_proposed"

        # Even in RESOLUTION_PROPOSED, staff cannot bypass citizen confirmation via /status
        assert (
            client.post(
                f"/api/v1/complaints/{cid}/status",
                headers=sup_h,
                json={"status": "closed", "reason": "Skip citizen confirmation"},
            ).status_code
            == 409
        )

        # 6. Unauthorized citizen confirmation attempts (unauthenticated, staff role, wrong citizen)
        assert (
            client.post(f"/api/v1/citizen/complaints/{cid}/resolution/confirm").status_code
            == 401
        )
        assert (
            client.post(
                f"/api/v1/citizen/complaints/{cid}/resolution/confirm",
                headers=off_h,
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/citizen/complaints/{cid}/resolution/confirm",
                headers=other_h,
            ).status_code
            == 403
        )

        # 7. Citizen disputes -> REOPENED, and direct RESOLVED/CLOSED remains blocked
        disp = client.post(
            f"/api/v1/citizen/complaints/{cid}/resolution/dispute",
            headers=owner_h,
            json={"reason": "Light still flickers after replacement."},
        )
        assert disp.status_code == 200
        assert disp.json()["status"] == "reopened"
        assert (
            client.post(
                f"/api/v1/complaints/{cid}/status",
                headers=off_h,
                json={"status": "resolved", "reason": "Resolve without re-proposal"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/complaints/{cid}/status",
                headers=sup_h,
                json={"status": "resolved", "reason": "Supervisor resolve without confirm"},
            ).status_code
            == 409
        )

        # 8. Re-propose resolution -> valid citizen confirmation -> RESOLVED -> CLOSED
        assert (
            client.post(
                f"/api/v1/complaints/{cid}/propose-resolution",
                headers=off_h,
                json={"resolution_summary": "Replaced fixture wiring and verified."},
            ).status_code
            == 200
        )
        conf = client.post(
            f"/api/v1/citizen/complaints/{cid}/resolution/confirm",
            headers=owner_h,
        )
        assert conf.status_code == 200
        assert conf.json()["status"] in {"resolved", "under_review"}
        if conf.json()["status"] == "under_review":
            assert (
                client.post(
                    f"/api/v1/complaints/{cid}/status",
                    headers=sup_h,
                    json={"status": "resolved", "reason": "Supervisor sign-off after confirm."},
                ).status_code
                == 200
            )

        # Now staff can close, AND if citizen disputes again after RESOLVED it reopens
        # Test dispute from RESOLVED first, then re-confirm and close:
        disp2 = client.post(
            f"/api/v1/citizen/complaints/{cid}/resolution/dispute",
            headers=owner_h,
            json={"reason": "Intermittent flicker returned overnight."},
        )
        assert disp2.status_code == 200
        assert disp2.json()["status"] == "reopened"

        # Old citizen_resolution_confirmed_at must NOT allow direct closure after dispute!
        assert (
            client.post(
                f"/api/v1/complaints/{cid}/status",
                headers=adm_h,
                json={"status": "closed", "reason": "Stale confirmation bypass"},
            ).status_code
            == 409
        )

        # Re-propose & confirm cleanly, then close
        assert (
            client.post(
                f"/api/v1/complaints/{cid}/propose-resolution",
                headers=off_h,
                json={"resolution_summary": "Replaced circuit breaker feed."},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/citizen/complaints/{cid}/resolution/confirm",
                headers=owner_h,
            ).status_code
            == 200
        )
        closed = client.post(
            f"/api/v1/complaints/{cid}/status",
            headers=sup_h,
            json={"status": "closed", "reason": "Citizen confirmed resolution."},
        )
        assert closed.status_code == 200
        assert closed.json()["status"] == "closed"

        # Verify audit trail preserved all steps
        audits = await container.audit_sink.list_entries(complaint_id=cid)
        actions = [a.action for a in audits]
        assert "resolution_proposed" in actions
        assert "resolution_disputed" in actions
        assert "resolution_confirmed" in actions
        assert "complaint_status_updated" in actions

        # 9. Sensitive complaint: officer direct RESOLVED/CLOSED -> 403;
        # supervisor direct RESOLVED/CLOSED before citizen confirm -> 409;
        # citizen confirm -> UNDER_REVIEW; supervisor sign-off -> RESOLVED -> CLOSED
        sens_sub = client.post(
            "/api/v1/complaints",
            headers=owner_h,
            json={
                "originating_channel": "web",
                "channel_user_ref": "STU-OWNER",
                "language": "en",
                "category_code": "other_general",
                "description": "Reporting severe harassment in lab block.",
                "location": "Lab Block",
                "urgency": "high",
                "confirmed_by_submitter": True,
            },
        )
        assert sens_sub.status_code == 201
        sens_cid = sens_sub.json()["complaint_id"]
        assert (
            client.post(
                f"/api/v1/complaints/{sens_cid}/status",
                headers=off_h,
                json={"status": "closed", "reason": "Officer close attempt on sensitive"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/complaints/{sens_cid}/status",
                headers=sup_h,
                json={"status": "closed", "reason": "Supervisor close before confirm"},
            ).status_code
            == 409
        )
        assert (
            client.post(
                f"/api/v1/complaints/{sens_cid}/propose-resolution",
                headers=off_h,
                json={"resolution_summary": "Protective action initiated."},
            ).status_code
            == 200
        )
        sens_conf = client.post(
            f"/api/v1/citizen/complaints/{sens_cid}/resolution/confirm",
            headers=owner_h,
        )
        assert sens_conf.status_code == 200
        assert sens_conf.json()["status"] == "under_review"
        assert (
            client.post(
                f"/api/v1/complaints/{sens_cid}/status",
                headers=sup_h,
                json={"status": "resolved", "reason": "Supervisor final sign-off"},
            ).status_code
            == 200
        )

        # 10. SR-001 / SEC-NEW-01: Officer cannot call /policy/evaluate with complaint_id;
        # even if AI_SYSTEM floods 25 later non-sensitive decisions,
        # sensitivity/human-review remains monotonic so officer still gets 403!
        assert (
            client.post(
                "/api/v1/policy/evaluate",
                headers=off_h,
                json={
                    "complaint_id": sens_cid,
                    "category_code": "facilities_maintenance",
                    "classification_confidence": 0.99,
                },
            ).status_code
            == 403
        )
        for _ in range(25):
            assert (
                client.post(
                    "/api/v1/policy/evaluate",
                    headers={"Authorization": "Bearer ai-tok"},
                    json={
                        "complaint_id": sens_cid,
                        "category_code": "facilities_maintenance",
                        "classification_confidence": 0.99,
                    },
                ).status_code
                == 200
            )
        assert (
            client.post(
                f"/api/v1/complaints/{sens_cid}/status",
                headers=off_h,
                json={"status": "closed", "reason": "Post-AI flood downgrade close attempt"},
            ).status_code
            == 403
        )
