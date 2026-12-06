"""PostgreSQL URL normalization and SSL argument extraction for asyncpg."""

from __future__ import annotations

from typing import Any

from sqlalchemy.engine.url import make_url

from app.core.errors import ValidationAppError

_SUPPORTED_PG_SCHEMES = frozenset(
    {
        "postgres",
        "postgresql",
        "postgresql+asyncpg",
        "postgresql+psycopg",
        "postgresql+psycopg2",
    }
)
_SUPPORTED_SSL_MODES = frozenset(
    {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}
)


def build_asyncpg_engine_config(
    raw_url: str,
    *,
    ssl_mode: str | None = None,
    connect_timeout: float = 10.0,
) -> tuple[str, dict[str, Any]]:
    """Normalize any PostgreSQL URL to postgresql+asyncpg and extract connect_args."""
    cleaned = raw_url.strip()
    if not cleaned:
        raise ValidationAppError(
            "Database URL cannot be empty.",
            code="invalid_database_url",
        )

    try:
        parsed = make_url(cleaned)
    except Exception as exc:
        raise ValidationAppError(
            "Database URL format is invalid.",
            code="invalid_database_url",
        ) from exc

    if parsed.drivername not in _SUPPORTED_PG_SCHEMES:
        raise ValidationAppError(
            "Only PostgreSQL database URLs are supported.",
            code="unsupported_database_scheme",
        )

    query = dict(parsed.query)
    url_ssl_mode_raw = query.pop("sslmode", None)
    url_ssl_mode = (
        url_ssl_mode_raw[0]
        if isinstance(url_ssl_mode_raw, tuple) and url_ssl_mode_raw
        else url_ssl_mode_raw
    )
    resolved_ssl = (
        ssl_mode.strip().lower()
        if ssl_mode
        else (str(url_ssl_mode).strip().lower() if url_ssl_mode else None)
    )

    connect_args: dict[str, Any] = {"timeout": connect_timeout}
    if resolved_ssl is not None:
        if resolved_ssl not in _SUPPORTED_SSL_MODES:
            raise ValidationAppError(
                "Unsupported PostgreSQL SSL mode.",
                code="invalid_database_ssl_mode",
            )
        connect_args["ssl"] = False if resolved_ssl == "disable" else resolved_ssl

    normalized = parsed.set(drivername="postgresql+asyncpg", query=query)
    return normalized.render_as_string(hide_password=False), connect_args
