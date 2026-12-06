"""PostgreSQL URL normalization and SSL argument extraction for asyncpg."""

from __future__ import annotations

import ssl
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
SECURE_DATABASE_SSL_MODES = frozenset({"require", "verify-ca", "verify-full"})


def _build_verified_ssl_context(*, check_hostname: bool) -> ssl.SSLContext:
    """Build strict TLS 1.2+ SSLContext for verify-ca / verify-full asyncpg connections."""
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = check_hostname
    context.verify_mode = ssl.CERT_REQUIRED
    return context


def build_asyncpg_engine_config(
    raw_url: str,
    *,
    ssl_mode: str | None = None,
    connect_timeout: float = 10.0,
    require_tls: bool = False,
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
    except Exception:
        # Suppress exception chaining so raw credentials in malformed URLs never leak in tracebacks.
        raise ValidationAppError(
            "Database URL format is invalid.",
            code="invalid_database_url",
        ) from None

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
        if resolved_ssl == "disable":
            connect_args["ssl"] = False
        elif resolved_ssl == "verify-ca":
            connect_args["ssl"] = _build_verified_ssl_context(check_hostname=False)
        elif resolved_ssl == "verify-full":
            connect_args["ssl"] = _build_verified_ssl_context(check_hostname=True)
        else:
            connect_args["ssl"] = resolved_ssl

    if require_tls and resolved_ssl not in SECURE_DATABASE_SSL_MODES:
        raise ValidationAppError(
            "Production PostgreSQL connections require SSL mode "
            "require, verify-ca, or verify-full.",
            code="insecure_database_tls",
        )

    normalized = parsed.set(drivername="postgresql+asyncpg", query=query)
    return normalized.render_as_string(hide_password=False), connect_args
