"""Integration tests for RBAC fail-closed auth, DI wiring, and error handling."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.core.config import Settings
from app.core.security import ActorContext
from app.main import create_app
from app.models.enums import Role
from tests.conftest import FixedClock, StubAuthVerifier, make_test_container

pytestmark = pytest.mark.integration


def test_auth_context_fails_closed_by_default(client: TestClient) -> None:
    response = client.get("/api/v1/auth/context")
    assert response.status_code == 401
    body = response.json()
    assert body["code"] == "authentication_required"
    assert body["request_id"] == response.headers["x-request-id"]


def test_auth_context_enforces_rbac_and_confidentiality_masking(
    test_settings: Settings,
    fixed_clock: FixedClock,
) -> None:
    verifier = StubAuthVerifier(
        {
            "student-masked": ActorContext(
                actor_id="STU20269911",
                role=Role.STUDENT,
                is_confidential_masked=True,
                scopes=("complaints:read",),
            ),
            "officer-plain": ActorContext(
                actor_id="OFF-42",
                role=Role.OFFICER,
                is_confidential_masked=False,
                scopes=("complaints:triage",),
            ),
            "ai-actor": ActorContext(
                actor_id="triage-agent",
                role=Role.AI_SYSTEM,
            ),
        }
    )
    container = make_test_container(
        test_settings,
        clock=fixed_clock,
        auth_verifier=verifier,
    )
    app = create_app(settings=test_settings, container=container)

    with TestClient(app) as local_client:
        masked_res = local_client.get(
            "/api/v1/auth/context",
            headers={"Authorization": "Bearer student-masked"},
        )
        assert masked_res.status_code == 200
        assert masked_res.json() == {
            "actor_id": "*******9911",
            "role": "student",
            "is_confidential_masked": True,
            "scopes": ["complaints:read"],
        }

        officer_res = local_client.get(
            "/api/v1/auth/context",
            headers={"Authorization": "Bearer officer-plain"},
        )
        assert officer_res.status_code == 200
        assert officer_res.json()["actor_id"] == "OFF-42"

        forbidden_res = local_client.get(
            "/api/v1/auth/context",
            headers={"Authorization": "Bearer ai-actor"},
        )
        assert forbidden_res.status_code == 403
        assert forbidden_res.json()["code"] == "forbidden"


def test_not_found_returns_standardized_error_envelope(client: TestClient) -> None:
    response = client.get("/api/v1/does-not-exist")
    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "http_404"
    assert body["request_id"] == response.headers["x-request-id"]


def test_validation_and_unhandled_exceptions_never_leak_secrets(
    test_settings: Settings,
    fixed_clock: FixedClock,
) -> None:
    container = make_test_container(test_settings, clock=fixed_clock)
    app = create_app(settings=test_settings, container=container)

    class _TestPayload(BaseModel):
        count: int

    @app.post("/_test/validate")
    async def _validate_route(payload: _TestPayload) -> dict[str, int]:
        return {"count": payload.count}

    @app.get("/_test/crash")
    async def _crash_route() -> None:
        raise RuntimeError("sensitive_db_password_leak_check")

    with TestClient(app, raise_server_exceptions=False) as local_client:
        val_res = local_client.post(
            "/_test/validate",
            json={"count": "secret-invalid-input"},
        )
        assert val_res.status_code == 422
        val_body = val_res.json()
        assert val_body["code"] == "validation_error"
        assert "secret-invalid-input" not in val_res.text

        crash_res = local_client.get("/_test/crash")
        assert crash_res.status_code == 500
        crash_body = crash_res.json()
        assert crash_body["code"] == "internal_server_error"
        assert "sensitive_db_password_leak_check" not in crash_res.text
        assert "Traceback" not in crash_res.text
        assert crash_body["request_id"] == crash_res.headers["x-request-id"]


def test_missing_service_container_returns_503(
    test_settings: Settings,
    fixed_clock: FixedClock,
) -> None:
    container = make_test_container(test_settings, clock=fixed_clock)
    app = create_app(settings=test_settings, container=container)
    del app.state.container

    with TestClient(app, raise_server_exceptions=False) as local_client:
        response = local_client.get("/health")

    assert response.status_code == 503
    assert response.json()["code"] == "container_not_initialized"


def test_default_module_app_boots_zero_config() -> None:
    from app.main import app as default_app

    with TestClient(default_app) as default_client:
        health = default_client.get("/health")
        v1_health = default_client.get("/api/v1/health")
        ready = default_client.get("/api/v1/health/ready")
        meta = default_client.get("/api/v1/meta")

    assert health.status_code == 200
    assert v1_health.status_code == 200
    assert ready.status_code == 200
    assert meta.status_code == 200
    assert meta.json()["phase"] == 1
