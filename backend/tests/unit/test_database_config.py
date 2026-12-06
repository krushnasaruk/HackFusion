"""Unit tests for database URL normalization, SSL mapping, and fail-closed config."""

from __future__ import annotations

import ssl

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.core.errors import ServiceUnavailableError, ValidationAppError
from app.database.url import build_asyncpg_engine_config
from app.main import create_app
from app.models.enums import Channel, Environment, Language, UrgencyLevel
from app.schemas.complaint import ComplaintCreateRequest

pytestmark = pytest.mark.unit


def test_build_asyncpg_engine_config_normalizes_schemes_and_sslmode() -> None:
    dsn1, args1 = build_asyncpg_engine_config(
        "postgres://user:pass@db.example.com:5432/app?sslmode=require",
        connect_timeout=7.5,
    )
    assert dsn1.startswith("postgresql+asyncpg://")
    assert "sslmode" not in dsn1
    assert args1 == {"timeout": 7.5, "ssl": "require"}

    dsn2, args2 = build_asyncpg_engine_config(
        "postgresql+psycopg://postgres:pw@localhost:5432/hf",
        ssl_mode="disable",
    )
    assert dsn2 == "postgresql+asyncpg://postgres:pw@localhost:5432/hf"
    assert args2 == {"timeout": 10.0, "ssl": False}


def test_build_asyncpg_engine_config_rejects_non_postgres_and_never_leaks_secret() -> None:
    with pytest.raises(ValidationAppError, match="Only PostgreSQL"):
        build_asyncpg_engine_config("sqlite+aiosqlite:///secret_local.db")

    with pytest.raises(ValidationAppError, match="cannot be empty"):
        build_asyncpg_engine_config("   ")

    with pytest.raises(ValidationAppError, match="Unsupported PostgreSQL SSL mode"):
        build_asyncpg_engine_config(
            "postgresql://u:super_secret_pw@localhost:5432/db",
            ssl_mode="invalid-ssl",
        )


def test_persistence_backend_resolution_and_production_safety() -> None:
    dev_mem = Settings.for_testing()
    assert dev_mem.resolved_persistence_backend == "memory"

    dev_pg = Settings.for_testing(
        database_url="postgresql://postgres:pw@localhost:5432/hf",
    )
    assert dev_pg.resolved_persistence_backend == "postgres"

    prod = Settings(
        _env_file=None,
        environment=Environment.PRODUCTION,
        debug=False,
        cors_allowed_origins=["https://portal.example.edu"],
        database_ssl_mode="require",
    )
    assert prod.resolved_persistence_backend == "postgres"

    with pytest.raises(ValidationError, match="In-memory persistence backend is forbidden"):
        Settings(
            _env_file=None,
            environment=Environment.PRODUCTION,
            debug=False,
            persistence_backend="memory",
            cors_allowed_origins=["https://portal.example.edu"],
        )


async def test_postgres_mode_without_url_fails_closed_never_falls_back_to_memory() -> None:
    settings = Settings.for_testing(persistence_backend="postgres", database_url=None)
    app = create_app(settings=settings)

    with TestClient(app) as client:
        live = client.get("/health")
        ready = client.get("/api/v1/health/ready")

    assert live.status_code == 200
    assert ready.status_code == 503
    assert ready.json()["code"] == "service_unavailable"

    container = app.state.container
    with pytest.raises(ServiceUnavailableError, match="DATABASE_URL is not configured"):
        await container.complaint_service.create_complaint(
            ComplaintCreateRequest(
                originating_channel=Channel.TELEGRAM,
                channel_user_ref="12345",
                language=Language.EN,
                category_code="other_general",
                description="Should never fall back to in-memory storage.",
                location="Library",
                urgency=UrgencyLevel.NORMAL,
                confirmed_by_submitter=True,
            )
        )


@pytest.mark.parametrize("bad_mode", [None, "disable", "allow", "prefer"])
def test_production_rejects_missing_or_insecure_database_ssl_mode(bad_mode: str | None) -> None:
    with pytest.raises(ValidationError, match="DATABASE_SSL_MODE"):
        Settings(
            _env_file=None,
            environment=Environment.PRODUCTION,
            debug=False,
            cors_allowed_origins=["https://portal.example.edu"],
            database_ssl_mode=bad_mode,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("good_mode", ["require", "verify-ca", "verify-full"])
def test_production_accepts_secure_database_ssl_modes(good_mode: str) -> None:
    prod = Settings(
        _env_file=None,
        environment=Environment.PRODUCTION,
        debug=False,
        cors_allowed_origins=["https://portal.example.edu"],
        database_ssl_mode=good_mode,  # type: ignore[arg-type]
    )
    assert prod.database_ssl_mode == good_mode


def test_build_asyncpg_engine_config_ssl_context_and_fail_closed_and_no_chaining() -> None:
    _, args_ca = build_asyncpg_engine_config(
        "postgresql://user:pw@db.example.com:5432/postgres",
        ssl_mode="verify-ca",
        require_tls=True,
    )
    ctx_ca = args_ca["ssl"]
    assert isinstance(ctx_ca, ssl.SSLContext)
    assert ctx_ca.verify_mode == ssl.CERT_REQUIRED
    assert ctx_ca.check_hostname is False

    _, args_full = build_asyncpg_engine_config(
        "postgresql://user:pw@db.example.com:5432/postgres",
        ssl_mode="verify-full",
        require_tls=True,
    )
    ctx_full = args_full["ssl"]
    assert isinstance(ctx_full, ssl.SSLContext)
    assert ctx_full.verify_mode == ssl.CERT_REQUIRED
    assert ctx_full.check_hostname is True

    with pytest.raises(ValidationAppError, match="require, verify-ca, or verify-full") as exc_tls:
        build_asyncpg_engine_config(
            "postgresql://user:pw@db.example.com:5432/postgres?sslmode=disable",
            require_tls=True,
        )
    assert exc_tls.value.code == "insecure_database_tls"

    with pytest.raises(ValidationAppError, match="invalid") as exc_parse:
        build_asyncpg_engine_config("not a :// valid url with secret_pw_123")
    assert exc_parse.value.__cause__ is None
    assert "secret_pw_123" not in str(exc_parse.value)
