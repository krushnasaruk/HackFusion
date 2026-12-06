"""Unit tests for AI Operations & Neural Network Observatory telemetry and APIs."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.security import ActorContext
from app.infrastructure.telemetry_repository import InMemoryTelemetryRepository
from app.main import create_app
from app.models.enums import Role
from app.models.observability import TelemetryEventRecord
from tests.conftest import StubAuthVerifier, make_test_container

pytestmark = pytest.mark.unit


async def test_observability_topology_executions_and_rbac() -> None:
    settings = Settings.for_testing()
    verifier = StubAuthVerifier(
        {
            "admin-tok": ActorContext(
                actor_id="ADM-1",
                role=Role.ADMIN,
                scopes=("ops:read", "staff:read", "staff:write", "analytics:read"),
            ),
            "student-tok": ActorContext(
                actor_id="STU-1",
                role=Role.STUDENT,
            ),
            "dept-sup-tok": ActorContext(
                actor_id="SUP-HOSTEL",
                role=Role.SUPERVISOR,
                department_code="hostel",
                scopes=("staff:read",),
            ),
            "dept-sup-ops-tok": ActorContext(
                actor_id="SUP-HOSTEL-OPS",
                role=Role.SUPERVISOR,
                department_code="hostel",
                scopes=("staff:read", "ops:read"),
            ),
        }
    )
    container = make_test_container(settings, auth_verifier=verifier)
    object.__setattr__(
        container.ai_triage_service,
        "_observability",
        container.observability_service,
    )
    object.__setattr__(
        container.complaint_service,
        "_observability",
        container.observability_service,
    )
    app = create_app(settings=settings, container=container)

    with TestClient(app) as client:
        # 1. RBAC: Student and unscoped department supervisor are denied
        assert (
            client.get(
                "/api/v1/observability/topology",
                headers={"Authorization": "Bearer student-tok"},
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/api/v1/observability/topology",
                headers={"Authorization": "Bearer dept-sup-tok"},
            ).status_code
            == 403
        )

        # 2. Trigger AI triage so real LangGraph + provider + policy spans are recorded
        triage_res = client.post(
            "/api/v1/ai/triage",
            headers={"Authorization": "Bearer student-tok"},
            json={
                "message": "Broken streetlight near North Hostel Block B for 3 days.",
                "language_hint": "en",
            },
        )
        assert triage_res.status_code == 200
        exec_id = triage_res.json()["execution_id"]

        # 3. Admin queries topology, execution list, and replay detail
        topo_res = client.get(
            "/api/v1/observability/topology",
            headers={"Authorization": "Bearer admin-tok"},
        )
        assert topo_res.status_code == 200
        topo = topo_res.json()
        assert topo["total_executions"] >= 1
        assert topo["cost_telemetry_available"] is False
        assert any(n["component_id"] == "deterministic_policy_engine" for n in topo["nodes"])
        assert any(n["execution_count"] >= 1 for n in topo["nodes"])

        list_res = client.get(
            "/api/v1/observability/executions",
            headers={"Authorization": "Bearer admin-tok"},
        )
        assert list_res.status_code == 200
        assert any(item["execution_id"] == exec_id for item in list_res.json()["items"])

        detail_res = client.get(
            f"/api/v1/observability/executions/{exec_id}",
            headers={"Authorization": "Bearer admin-tok"},
        )
        assert detail_res.status_code == 200
        detail = detail_res.json()
        assert detail["execution_id"] == exec_id
        assert "ai_provider" in detail["participating_components"]
        assert "deterministic_policy_engine" in detail["participating_components"]
        assert len(detail["active_edge_ids"]) >= 1
        assert "Broken streetlight" not in detail_res.text

        # 4. Department-scoped supervisor even WITH ops:read scope is unconditionally denied
        for path in (
            "/api/v1/observability/topology",
            "/api/v1/observability/executions",
            f"/api/v1/observability/executions/{exec_id}",
        ):
            assert (
                client.get(
                    path,
                    headers={"Authorization": "Bearer dept-sup-ops-tok"},
                ).status_code
                == 403
            )


async def test_telemetry_repository_sanitizes_secrets_and_error_details() -> None:
    repo = InMemoryTelemetryRepository()
    now = datetime.now(UTC)
    await repo.record_events(
        [
            TelemetryEventRecord(
                execution_id="exec-redact-1",
                component_id="ai_provider",
                component_type="llm_provider",
                event_type="invocation",
                status="failed",
                started_at=now,
                created_at=now,
                input_summary={
                    "description": "raw citizen narrative",
                    "api_key": "secret-123",
                    "channel": "web",
                },
                output_summary={"token": "tok-xyz", "category": "water"},
                error_detail=(
                    "Failed connecting to postgresql://user:pass@db.example:5432/app "
                    "with Bearer eyJhbGciOiJIUzI1NiJ9.abc.def for citizen@example.com"
                ),
            )
        ]
    )
    events = await repo.get_execution_events("exec-redact-1")
    assert len(events) == 1
    ev = events[0]
    assert "description" not in ev.input_summary
    assert ev.input_summary["api_key"] != "secret-123"
    assert ev.input_summary["channel"] == "web"
    assert ev.output_summary["token"] != "tok-xyz"
    assert ev.error_detail is not None
    assert "user:pass" not in ev.error_detail
    assert "eyJhbGciOiJIUzI1NiJ9" not in ev.error_detail
    assert "citizen@example.com" not in ev.error_detail


async def test_observatory_distinguishes_failed_executions_from_missing_telemetry() -> None:
    settings = Settings.for_testing()
    verifier = StubAuthVerifier(
        {
            "admin-tok": ActorContext(
                actor_id="ADM-1",
                role=Role.ADMIN,
                scopes=("ops:read",),
            ),
        }
    )
    container = make_test_container(settings, auth_verifier=verifier)
    app = create_app(settings=settings, container=container)
    now = datetime.now(UTC)
    assert container.observability_service is not None
    await container.observability_service.record_spans(
        [
            TelemetryEventRecord(
                execution_id="exec-failed-1",
                component_id="ai_provider",
                component_type="llm_provider",
                event_type="invocation",
                status="failed",
                error_code="provider_timeout",
                error_detail="Upstream timeout after 10s",
                started_at=now,
                created_at=now,
            )
        ]
    )

    with TestClient(app) as client:
        admin_h = {"Authorization": "Bearer admin-tok"}
        failed_detail = client.get(
            "/api/v1/observability/executions/exec-failed-1",
            headers=admin_h,
        )
        assert failed_detail.status_code == 200
        body = failed_detail.json()
        assert body["status"] == "failed"
        assert body["spans"][0]["error_code"] == "provider_timeout"

        missing = client.get(
            "/api/v1/observability/executions/exec-does-not-exist",
            headers=admin_h,
        )
        assert missing.status_code == 404
