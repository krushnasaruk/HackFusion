"""Unit tests for application settings and production safety validation."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.models.enums import Environment

pytestmark = pytest.mark.unit


def test_default_settings_load_without_env_file() -> None:
    settings = Settings(_env_file=None)
    assert settings.environment == Environment.DEVELOPMENT
    assert settings.is_development is True
    assert settings.is_testing is False
    assert settings.api_v1_prefix == "/api/v1"
    assert settings.log_level == "INFO"
    assert settings.log_format == "json"
    assert settings.is_database_configured is False


def test_development_and_testing_presets() -> None:
    dev = Settings.for_development(_env_file=None)
    assert dev.is_development is True
    assert dev.debug is True
    assert dev.log_format == "console"

    testing = Settings.for_testing()
    assert testing.is_testing is True
    assert testing.debug is False
    assert testing.log_level == "DEBUG"
    assert testing.observability_enabled is False


def test_blank_database_url_normalizes_to_none() -> None:
    settings = Settings(_env_file=None, database_url="   ")  # type: ignore[arg-type]
    assert settings.database_url is None
    assert settings.is_database_configured is False


def test_non_empty_database_url_masks_secret_in_repr() -> None:
    secret_dsn = "postgresql+psycopg://postgres:super_secret_pw@localhost:5432/app"
    settings = Settings(_env_file=None, database_url=secret_dsn)  # type: ignore[arg-type]
    assert settings.is_database_configured is True
    assert "super_secret_pw" not in repr(settings)
    assert "super_secret_pw" not in str(settings)


def test_case_insensitive_logging_and_env_normalization() -> None:
    settings = Settings(
        _env_file=None,
        environment="TEST",  # type: ignore[arg-type]
        log_level="debug",  # type: ignore[arg-type]
        log_format="CONSOLE",  # type: ignore[arg-type]
    )
    assert settings.environment == Environment.TEST
    assert settings.log_level == "DEBUG"
    assert settings.log_format == "console"


def test_invalid_configuration_values_raise_validation_error() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, port=0)

    with pytest.raises(ValidationError):
        Settings(_env_file=None, port=70000)

    with pytest.raises(ValidationError):
        Settings(_env_file=None, environment="invalid_env")  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        Settings(_env_file=None, log_level="TRACE")  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        Settings(_env_file=None, cors_allowed_origins=["   "])


def test_api_prefix_validation_and_trailing_slash_normalization() -> None:
    settings = Settings(_env_file=None, api_v1_prefix="/api/v2/")
    assert settings.api_v1_prefix == "/api/v2"

    with pytest.raises(ValidationError):
        Settings(_env_file=None, api_v1_prefix="api/v1")

    with pytest.raises(ValidationError):
        Settings(_env_file=None, api_v1_prefix="/")


def test_production_safety_rejects_debug_and_wildcard_cors() -> None:
    with pytest.raises(ValidationError, match="DEBUG cannot be enabled"):
        Settings(_env_file=None, environment=Environment.PRODUCTION, debug=True)

    with pytest.raises(ValidationError, match="Wildcard CORS origin"):
        Settings(
            _env_file=None,
            environment=Environment.PRODUCTION,
            cors_allowed_origins=["*"],
        )

    prod_settings = Settings(
        _env_file=None,
        environment=Environment.PRODUCTION,
        debug=False,
        cors_allowed_origins=["https://grievance.example.edu"],
        database_ssl_mode="require",
    )
    assert prod_settings.is_production is True
