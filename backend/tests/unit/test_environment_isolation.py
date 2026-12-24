"""Unit and isolation tests verifying configuration separation across environments."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings, clear_settings_cache, get_settings
from app.main import create_app
from app.models.enums import Environment

pytestmark = pytest.mark.unit


def test_for_testing_ignores_dotenv_file_on_disk(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "ENVIRONMENT=production\nAPP_NAME=LeakedDotenvApp\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("APP_NAME", raising=False)

    isolated_test_settings = Settings.for_testing()
    assert isolated_test_settings.environment == Environment.TEST
    assert isolated_test_settings.app_name == "TakrarSetu Grievance Redressal API"


def test_environment_variable_changes_isolate_via_cache_clear(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_settings_cache()
    try:
        # A developer's own .env may switch this on, and staging refuses it.
        monkeypatch.setenv("AUTH_DEV_LOGIN_ENABLED", "false")
        monkeypatch.setenv("ENVIRONMENT", "test")
        monkeypatch.setenv("APP_NAME", "TakrarSetu Test Instance")
        s1 = get_settings()
        assert s1.environment == Environment.TEST
        assert s1.app_name == "TakrarSetu Test Instance"

        clear_settings_cache()
        monkeypatch.delenv("ENVIRONMENT", raising=False)
        monkeypatch.setenv("APP_ENV", "staging")
        monkeypatch.setenv("APP_NAME", "TakrarSetu Staging Instance")
        s2 = get_settings()
        assert s2.environment == Environment.STAGING
        assert s2.app_name == "TakrarSetu Staging Instance"
    finally:
        clear_settings_cache()


def test_multiple_app_instances_remain_isolated() -> None:
    dev_settings = Settings.for_development(_env_file=None, api_v1_prefix="/api/dev-v1")
    test_settings = Settings.for_testing(api_v1_prefix="/api/test-v1")

    dev_app = create_app(settings=dev_settings)
    test_app = create_app(settings=test_settings)

    with TestClient(dev_app) as dev_client, TestClient(test_app) as test_client:
        dev_health = dev_client.get("/health")
        test_health = test_client.get("/health")
        dev_v1 = dev_client.get("/api/dev-v1/health")
        test_v1_on_dev = dev_client.get("/api/test-v1/health")
        test_v1 = test_client.get("/api/test-v1/health")

    assert dev_health.status_code == 200
    assert dev_health.json()["environment"] == "development"
    assert test_health.status_code == 200
    assert test_health.json()["environment"] == "test"
    assert dev_v1.status_code == 200
    assert test_v1_on_dev.status_code == 404
    assert test_v1.status_code == 200
