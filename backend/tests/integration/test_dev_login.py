"""Password-free developer sign-in: works only when switched on, never outside development."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from app.core.config import Settings
from app.main import create_app
from app.models.enums import Environment
from tests.conftest import FixedClock, make_test_container

pytestmark = pytest.mark.integration


def _client(*, enabled: bool) -> TestClient:
    settings = Settings.for_testing(
        auth_signing_secret=SecretStr("dev-login-test-signing-secret-32-chars"),
        auth_dev_login_enabled=enabled,
    )
    container = make_test_container(settings, clock=FixedClock())
    return TestClient(create_app(settings=settings, container=container))


def test_dev_login_is_off_by_default() -> None:
    with _client(enabled=False) as client:
        res = client.post("/api/v1/auth/dev-login", json={"role": "admin"})
    assert res.status_code == 404


@pytest.mark.parametrize("role", ["student", "officer", "supervisor", "admin"])
def test_dev_login_issues_a_working_session_for_each_role(role: str) -> None:
    with _client(enabled=True) as client:
        res = client.post("/api/v1/auth/dev-login", json={"role": role})
        assert res.status_code == 200
        body = res.json()
        assert body["role"] == role
        context = client.get(
            "/api/v1/auth/context",
            headers={"Authorization": f"Bearer {body['access_token']}"},
        )
        assert context.status_code == 200
        assert context.json()["role"] == role


@pytest.mark.parametrize("environment", [Environment.PRODUCTION, Environment.STAGING])
def test_dev_login_setting_is_refused_outside_development(environment: Environment) -> None:
    with pytest.raises(ValidationError, match="AUTH_DEV_LOGIN_ENABLED"):
        Settings(_env_file=None, environment=environment, auth_dev_login_enabled=True)
