"""Integration tests for GET /health, /api/v1/health, and readiness endpoints."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies import get_database_probe
from app.core.config import Settings
from app.main import create_app
from app.models.enums import Environment, HealthStatus
from tests.conftest import FixedClock, StubDatabaseProbe, make_test_container

pytestmark = pytest.mark.integration


def test_root_health_returns_expected_fields_without_internal_leaks(
    client: TestClient,
) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert "x-request-id" in response.headers

    payload = response.json()
    assert payload == {
        "status": "ok",
        "service": "HackFusion Grievance Redressal API",
        "version": "0.1.0",
        "environment": "test",
    }


def test_versioned_health_mirrors_root_health(client: TestClient) -> None:
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "HackFusion Grievance Redressal API",
        "version": "0.1.0",
        "environment": "test",
    }


def test_health_never_exposes_database_dsn_or_secrets() -> None:
    secret_dsn = "postgresql+psycopg://postgres:top_secret_password@db.internal:5432/prod"
    settings = Settings(
        _env_file=None,
        environment=Environment.TEST,
        database_url=secret_dsn,  # type: ignore[arg-type]
        database_connect_timeout=0.5,
    )
    app = create_app(settings=settings)
    with TestClient(app) as local_client:
        health_res = local_client.get("/health")
        ready_res = local_client.get("/api/v1/health/ready")

    assert health_res.status_code == 200
    assert "top_secret_password" not in health_res.text
    assert "db.internal" not in health_res.text
    assert "postgresql" not in health_res.text

    assert ready_res.status_code == 503
    assert ready_res.json()["code"] == "service_unavailable"
    assert ready_res.json()["details"]["checks"] == {"database": {"status": "unhealthy"}}
    assert "top_secret_password" not in ready_res.text
    assert "db.internal" not in ready_res.text
    assert "postgresql" not in ready_res.text


def test_readiness_returns_ok_with_default_phase1_container() -> None:
    settings = Settings.for_testing()
    app = create_app(settings=settings)
    with TestClient(app) as local_client:
        response = local_client.get("/health/ready")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["checks"] == {"database": {"status": "ok"}}


def test_readiness_returns_503_when_database_probe_unhealthy(
    test_settings: Settings,
    fixed_clock: FixedClock,
) -> None:
    unhealthy_probe = StubDatabaseProbe(
        status=HealthStatus.UNHEALTHY,
        backend="postgresql",
        detail="Connection refused.",
    )
    container = make_test_container(
        test_settings,
        clock=fixed_clock,
        database_probe=unhealthy_probe,
    )
    app = create_app(settings=test_settings, container=container)

    with TestClient(app) as local_client:
        response = local_client.get("/api/v1/health/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "service_unavailable"
    assert body["details"]["checks"]["database"]["status"] == "unhealthy"
    assert "Connection refused" not in response.text
    assert body["request_id"] == response.headers["x-request-id"]


def test_readiness_respects_fastapi_dependency_overrides(
    test_settings: Settings,
    fixed_clock: FixedClock,
) -> None:
    container = make_test_container(test_settings, clock=fixed_clock)
    app = create_app(settings=test_settings, container=container)
    app.dependency_overrides[get_database_probe] = lambda: StubDatabaseProbe(
        status=HealthStatus.UNHEALTHY,
        backend="override",
        detail="Injected outage.",
    )

    with TestClient(app) as local_client:
        response = local_client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["details"]["checks"]["database"]["status"] == "unhealthy"
