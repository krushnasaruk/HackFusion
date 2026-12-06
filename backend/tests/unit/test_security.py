"""Unit tests for PII masking, redaction, and RBAC enforcement helpers."""

from __future__ import annotations

import pytest

from app.core.errors import AuthenticationError, AuthorizationError
from app.core.security import (
    REDACTED_VALUE,
    ActorContext,
    ensure_actor_authorized,
    mask_email,
    mask_identifier,
    mask_phone,
    redact_sensitive_fields,
)
from app.models.enums import Role

pytestmark = pytest.mark.unit


def test_mask_email_variants() -> None:
    assert mask_email("alice.sharma@university.edu") == "a***@university.edu"
    assert mask_email("x@domain.org") == "*@domain.org"
    assert mask_email("not-an-email") == "**********il"


def test_mask_phone_variants() -> None:
    assert mask_phone("+919876543210") == "+********3210"
    assert mask_phone("9876543210") == "******3210"
    assert mask_phone("1234") == "****"
    assert mask_phone("") == ""


def test_mask_identifier_variants() -> None:
    assert mask_identifier("STU20269911") == "*******9911"
    assert mask_identifier("1234") == "****"
    assert mask_identifier("123456", visible_tail=0) == "******"
    assert mask_identifier("") == ""


def test_redact_sensitive_fields_recurses_nested_structures() -> None:
    payload = {
        "request_id": "req-1",
        "Password": "my-secret-password",
        "nested": {
            "email": "student@example.edu",
            "status": "ok",
            "items": [
                {"token": "tok-123", "channel": "telegram"},
                {"API_KEY": "key-456", "count": 2},
            ],
        },
    }

    redacted = redact_sensitive_fields(payload)
    assert redacted["request_id"] == "req-1"
    assert redacted["Password"] == REDACTED_VALUE
    assert redacted["nested"]["email"] == REDACTED_VALUE
    assert redacted["nested"]["status"] == "ok"
    assert redacted["nested"]["items"][0] == {
        "token": REDACTED_VALUE,
        "channel": "telegram",
    }
    assert redacted["nested"]["items"][1] == {
        "API_KEY": REDACTED_VALUE,
        "count": 2,
    }


def test_ensure_actor_authorized_enforces_fail_closed_rbac() -> None:
    with pytest.raises(AuthenticationError):
        ensure_actor_authorized(None, [Role.STUDENT])

    student = ActorContext(actor_id="stu-1", role=Role.STUDENT)
    with pytest.raises(AuthorizationError):
        ensure_actor_authorized(student, [Role.OFFICER, Role.ADMIN])

    officer = ActorContext(actor_id="off-1", role=Role.OFFICER)
    authorized = ensure_actor_authorized(officer, [Role.OFFICER, Role.ADMIN])
    assert authorized == officer
