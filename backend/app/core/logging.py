"""Structured logging configuration with request correlation and redaction."""

from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, Literal

from app.core.security import redact_sensitive_fields

APP_LOGGER_NAME = "hackfusion"
request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

_TELEGRAM_BOT_URL_TOKEN_PATTERN = re.compile(r"bot\d+:[A-Za-z0-9_-]{20,}")
_BEARER_TOKEN_PATTERN = re.compile(
    r"Bearer\s+[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+",
    re.IGNORECASE,
)
_DSN_CREDENTIAL_PATTERN = re.compile(
    r"(postgres(?:ql)?(?:\+\w+)?://[^:/@\s]+:)([^@\s]+)(@)",
    re.IGNORECASE,
)


def scrub_secret_patterns(text: str) -> str:
    """Scrub embedded bot tokens, bearer JWTs, and DSN passwords from log text."""
    scrubbed = _TELEGRAM_BOT_URL_TOKEN_PATTERN.sub("bot[REDACTED]", text)
    scrubbed = _BEARER_TOKEN_PATTERN.sub("Bearer [REDACTED]", scrubbed)
    return _DSN_CREDENTIAL_PATTERN.sub(r"\1[REDACTED]\3", scrubbed)


class RequestIdFilter(logging.Filter):
    """Attach the active request correlation ID to every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get() or "-"
        return True


class JsonLogFormatter(logging.Formatter):
    """Single-line JSON formatter with automatic sensitive-field redaction."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": scrub_secret_patterns(record.getMessage()),
            "request_id": getattr(record, "request_id", "-"),
        }
        context = getattr(record, "context", None)
        if isinstance(context, dict):
            payload["context"] = redact_sensitive_fields(context)
        if record.exc_info:
            payload["exception"] = scrub_secret_patterns(self.formatException(record.exc_info))
        return json.dumps(payload, default=str, ensure_ascii=False)


class ConsoleLogFormatter(logging.Formatter):
    """Human-readable log formatter for local development."""

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(record.created, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        request_id = getattr(record, "request_id", "-")
        message = scrub_secret_patterns(record.getMessage())
        base = f"{timestamp} [{record.levelname}] {record.name} [req={request_id}] {message}"
        context = getattr(record, "context", None)
        if isinstance(context, dict):
            safe_ctx = redact_sensitive_fields(context)
            base = f"{base} context={json.dumps(safe_ctx, default=str, ensure_ascii=False)}"
        if record.exc_info:
            base = f"{base}\n{scrub_secret_patterns(self.formatException(record.exc_info))}"
        return base


def configure_logging(
    *,
    level: str = "INFO",
    log_format: Literal["json", "console"] = "json",
) -> logging.Logger:
    """Idempotently configure the application logger and quiet verbose HTTP client logs."""
    logger = logging.getLogger(APP_LOGGER_NAME)
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logger.setLevel(numeric_level)
    logger.propagate = False

    handler = logging.StreamHandler(sys.stdout)
    handler.setLevel(numeric_level)
    handler.addFilter(RequestIdFilter())
    handler.setFormatter(JsonLogFormatter() if log_format == "json" else ConsoleLogFormatter())

    logger.handlers.clear()
    logger.addHandler(handler)

    # Prevent httpx/httpcore INFO logs from emitting Telegram Bot API URLs with tokens.
    for noisy_logger in ("httpx", "httpcore", "telegram"):
        logging.getLogger(noisy_logger).setLevel(logging.WARNING)

    return logger
