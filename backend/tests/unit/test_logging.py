"""Unit tests for structured JSON/console logging and request_id propagation."""

from __future__ import annotations

import json
import logging

import pytest

from app.core.logging import (
    APP_LOGGER_NAME,
    ConsoleLogFormatter,
    JsonLogFormatter,
    RequestIdFilter,
    configure_logging,
    request_id_var,
)
from app.core.security import REDACTED_VALUE

pytestmark = pytest.mark.unit


def test_json_formatter_includes_request_id_and_redacts_context() -> None:
    formatter = JsonLogFormatter()
    req_filter = RequestIdFilter()

    record = logging.LogRecord(
        name=APP_LOGGER_NAME,
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg="Test message",
        args=(),
        exc_info=None,
    )
    record.context = {"email": "secret@example.edu", "status": "ok"}

    token = request_id_var.set("req-abc-999")
    try:
        assert req_filter.filter(record) is True
        parsed = json.loads(formatter.format(record))
    finally:
        request_id_var.reset(token)

    assert parsed["message"] == "Test message"
    assert parsed["request_id"] == "req-abc-999"
    assert parsed["context"]["email"] == REDACTED_VALUE
    assert parsed["context"]["status"] == "ok"


def test_console_formatter_redacts_sensitive_context() -> None:
    formatter = ConsoleLogFormatter()
    record = logging.LogRecord(
        name=APP_LOGGER_NAME,
        level=logging.WARNING,
        pathname=__file__,
        lineno=20,
        msg="Warn event",
        args=(),
        exc_info=None,
    )
    record.request_id = "req-42"
    record.context = {"token": "raw-jwt-secret", "path": "/health/live"}

    formatted = formatter.format(record)
    assert "[req=req-42]" in formatted
    assert "raw-jwt-secret" not in formatted
    assert REDACTED_VALUE in formatted


def test_configure_logging_is_idempotent() -> None:
    logger1 = configure_logging(level="DEBUG", log_format="json")
    logger2 = configure_logging(level="INFO", log_format="console")
    assert logger1 is logger2
    assert len(logger2.handlers) == 1
    assert logger2.level == logging.INFO
