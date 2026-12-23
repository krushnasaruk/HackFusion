"""Authentication session endpoints issuing short-lived HS256 JWTs when configured."""

from __future__ import annotations

import hmac
import secrets
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.api.dependencies import (
    get_app_settings,
    get_audit_sink,
    get_citizen_challenge_repository,
    get_clock,
    get_complaint_repository,
    get_master_data_service,
    get_notification_service,
)
from app.core.config import Settings
from app.core.errors import AuthenticationError, ServiceUnavailableError
from app.core.logging import request_id_var
from app.core.security import (
    create_signed_token,
    hash_verification_challenge,
    mask_identifier,
    verify_challenge_hash,
)
from app.interfaces.audit import AuditSink
from app.interfaces.clock import Clock
from app.interfaces.complaint import ComplaintRepository
from app.interfaces.phase8 import CitizenChallengeRepository
from app.models.audit import AuditEntry
from app.models.complaint import ComplaintRecord
from app.models.enums import ActorType, Channel, Environment, NotificationChannel, Role
from app.models.ids import parse_complaint_id
from app.models.phase8 import CitizenChallengeRecord
from app.notifications.service import UnifiedNotificationService
from app.schemas.phase8 import (
    AuthTokenResponse,
    CitizenChallengeRequest,
    CitizenChallengeResponse,
    CitizenTrackAuthRequest,
    DemoDepartmentAuthRequest,
    StaffLoginRequest,
)
from app.services.master_data_service import MasterDataService

router = APIRouter(prefix="/auth", tags=["auth"])

_DEV_STAFF_DIRECTORY: dict[str, tuple[str, Role, str | None, tuple[str, ...]]] = {
    "officer": (
        "OFF-001",
        Role.OFFICER,
        None,
        ("complaints:read", "complaints:triage", "complaints:manage"),
    ),
    "officer_hostel": (
        "OFF-HOSTEL-01",
        Role.OFFICER,
        "hostel",
        ("complaints:read", "complaints:triage", "complaints:manage"),
    ),
    "supervisor": (
        "SUP-001",
        Role.SUPERVISOR,
        None,
        ("complaints:read", "complaints:manage", "supervisor:review", "analytics:read", "ops:read"),
    ),
    "supervisor_hostel": (
        "SUP-HOSTEL-01",
        Role.SUPERVISOR,
        "hostel",
        ("complaints:read", "complaints:manage", "supervisor:review", "analytics:read"),
    ),
    "admin": (
        "ADM-001",
        Role.ADMIN,
        None,
        ("complaints:read", "complaints:manage", "admin:all", "ops:read"),
    ),
    "student": (
        "STU-WEB-01",
        Role.STUDENT,
        None,
        ("complaints:read", "complaints:respond", "notifications:read"),
    ),
}


def _require_signing_secret(settings: Settings) -> str:
    if (
        settings.auth_signing_secret is None
        or not settings.auth_signing_secret.get_secret_value().strip()
    ):
        raise ServiceUnavailableError(
            "Token authentication signing secret is not configured.",
            code="auth_not_configured",
        )
    return settings.auth_signing_secret.get_secret_value().strip()


@router.post("/login", response_model=AuthTokenResponse)
async def staff_login(
    payload: StaffLoginRequest,
    request: Request,
    settings: Annotated[Settings, Depends(get_app_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> AuthTokenResponse:
    """Authenticate configured development staff accounts cleanly (strictly disabled in prod)."""
    _ = request
    signing_secret = _require_signing_secret(settings)
    if settings.environment == Environment.PRODUCTION or not settings.auth_demo_accounts_enabled:
        raise AuthenticationError(
            "Interactive credential login is disabled in this environment; "
            "supply an SSO bearer token.",
            code="interactive_login_disabled",
        )
    if (
        settings.auth_demo_password is None
        or not settings.auth_demo_password.get_secret_value().strip()
    ):
        raise ServiceUnavailableError(
            "Development login password is not configured.",
            code="auth_demo_password_missing",
        )

    expected_pw = settings.auth_demo_password.get_secret_value()
    username_key = payload.username.strip().lower()
    account = _DEV_STAFF_DIRECTORY.get(username_key)
    pw_ok = hmac.compare_digest(payload.password, expected_pw)
    if account is None or not pw_ok:
        raise AuthenticationError("Invalid credentials.", code="invalid_credentials")

    actor_id, role, dept_code, scopes = account
    token = create_signed_token(
        actor_id=actor_id,
        role=role,
        signing_secret=signing_secret,
        issuer=settings.auth_issuer,
        ttl_seconds=settings.auth_token_ttl_seconds,
        now=clock.now_utc(),
        department_code=dept_code,
        scopes=scopes,
        channel="web" if role == Role.STUDENT else None,
        channel_user_ref=actor_id if role == Role.STUDENT else None,
    )
    return AuthTokenResponse(
        access_token=token,
        expires_in=settings.auth_token_ttl_seconds,
        actor_id=actor_id,
        role=role,
        department_code=dept_code,
        scopes=list(scopes),
    )


@router.get("/demo-departments")
async def list_demo_departments(
    settings: Annotated[Settings, Depends(get_app_settings)],
    master_service: Annotated[MasterDataService, Depends(get_master_data_service)],
) -> dict[str, list[dict[str, str]]]:
    """List active departments for non-production demo mode selection."""
    if settings.environment == Environment.PRODUCTION or not settings.auth_demo_accounts_enabled:
        raise AuthenticationError(
            "Demo department selector is disabled in this environment.",
            code="interactive_login_disabled",
        )
    res = await master_service.list_departments(include_inactive=False, limit=100, offset=0)
    return {
        "items": [
            {
                "department_code": d.department_code,
                "department_name": d.department_name,
            }
            for d in res.items
        ]
    }


@router.post("/demo-department", response_model=AuthTokenResponse)
async def demo_department_login(
    payload: DemoDepartmentAuthRequest,
    settings: Annotated[Settings, Depends(get_app_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> AuthTokenResponse:
    """Issue a signed JWT for prototype department dashboard demo mode (non-production only)."""
    signing_secret = _require_signing_secret(settings)
    if settings.environment == Environment.PRODUCTION or not settings.auth_demo_accounts_enabled:
        raise AuthenticationError(
            "Demo department mode is disabled in this environment.",
            code="interactive_login_disabled",
        )

    role_map: dict[str, tuple[Role, tuple[str, ...]]] = {
        "officer": (
            Role.OFFICER,
            ("complaints:read", "complaints:triage", "complaints:manage"),
        ),
        "supervisor": (
            Role.SUPERVISOR,
            (
                "complaints:read",
                "complaints:manage",
                "supervisor:review",
                "analytics:read",
                "ops:read",
            ),
        ),
        "admin": (
            Role.ADMIN,
            ("complaints:read", "complaints:manage", "admin:all", "ops:read"),
        ),
    }
    role_enum, scopes = role_map[payload.role]
    dept_clean = (
        payload.department_code.strip().lower()
        if payload.department_code and payload.department_code.strip() and role_enum != Role.ADMIN
        else None
    )
    actor_id = (
        f"DEMO-{role_enum.value.upper()}-{dept_clean.upper()}"
        if dept_clean
        else f"DEMO-{role_enum.value.upper()}"
    )
    token = create_signed_token(
        actor_id=actor_id,
        role=role_enum,
        signing_secret=signing_secret,
        issuer=settings.auth_issuer,
        ttl_seconds=settings.auth_token_ttl_seconds,
        now=clock.now_utc(),
        department_code=dept_clean,
        scopes=scopes,
    )
    return AuthTokenResponse(
        access_token=token,
        expires_in=settings.auth_token_ttl_seconds,
        actor_id=actor_id,
        role=role_enum,
        department_code=dept_clean,
        scopes=list(scopes),
    )


_CHALLENGE_NOTIFICATION_CHANNELS: dict[Channel, NotificationChannel] = {
    Channel.TELEGRAM: NotificationChannel.TELEGRAM,
    Channel.WHATSAPP: NotificationChannel.WHATSAPP,
}


async def _load_verified_complaint_subject(
    *,
    complaint_id: str,
    originating_channel: Channel,
    channel_user_ref: str,
    complaint_repo: ComplaintRepository,
) -> tuple[str, str, ComplaintRecord]:
    cleaned_id = complaint_id.strip().upper()
    try:
        parse_complaint_id(cleaned_id)
    except Exception as exc:
        raise AuthenticationError(
            "Invalid grievance reference or channel identity.",
            code="invalid_citizen_credentials",
        ) from exc

    record = await complaint_repo.get_by_id(cleaned_id)
    provided_ref = channel_user_ref.strip()
    if (
        record is None
        or record.originating_channel != originating_channel
        or not hmac.compare_digest(record.channel_user_ref, provided_ref)
    ):
        raise AuthenticationError(
            "Invalid grievance reference or channel identity.",
            code="invalid_citizen_credentials",
        )
    return cleaned_id, provided_ref, record


async def _record_citizen_auth_audit(
    audit_sink: AuditSink,
    *,
    complaint_id: str,
    channel: Channel,
    channel_user_ref: str,
    action: str,
    reason: str,
    timestamp: datetime,
    challenge_id: str | None = None,
    request_id: str | None = None,
    extra_metadata: dict[str, object] | None = None,
) -> None:
    meta: dict[str, object] = {
        "channel": channel.value,
        **({"challenge_id": challenge_id} if challenge_id else {}),
        **(extra_metadata or {}),
    }
    await audit_sink.record(
        AuditEntry(
            complaint_id=complaint_id,
            actor_type=ActorType.SYSTEM,
            actor_id=f"{channel.value}:{mask_identifier(channel_user_ref)}",
            action=action,
            timestamp=timestamp,
            component_id="citizen_challenge_auth",
            reason=reason,
            request_id=request_id,
            metadata=meta,
        )
    )


@router.post("/citizen/challenge", response_model=CitizenChallengeResponse)
async def issue_citizen_verification_challenge(
    payload: CitizenChallengeRequest,
    request: Request,
    settings: Annotated[Settings, Depends(get_app_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    complaint_repo: Annotated[ComplaintRepository, Depends(get_complaint_repository)],
    challenge_repo: Annotated[
        CitizenChallengeRepository, Depends(get_citizen_challenge_repository)
    ],
    notification_service: Annotated[UnifiedNotificationService, Depends(get_notification_service)],
    audit_sink: Annotated[AuditSink, Depends(get_audit_sink)],
) -> CitizenChallengeResponse:
    """Issue a hashed single-use OTP to the verified originating citizen channel."""
    signing_secret = _require_signing_secret(settings)
    cleaned_id, provided_ref, record = await _load_verified_complaint_subject(
        complaint_id=payload.complaint_id,
        originating_channel=payload.originating_channel,
        channel_user_ref=payload.channel_user_ref,
        complaint_repo=complaint_repo,
    )
    notif_channel = _CHALLENGE_NOTIFICATION_CHANNELS.get(record.originating_channel)
    if notif_channel is None:
        raise ServiceUnavailableError(
            "Out-of-band citizen verification is unavailable for this submission channel.",
            code="citizen_challenge_channel_unsupported",
        )

    now = clock.now_utc()
    code = f"{100_000 + secrets.randbelow(900_000)}"
    challenge_stub = CitizenChallengeRecord(
        complaint_id=cleaned_id,
        originating_channel=record.originating_channel,
        channel_user_ref=provided_ref,
        code_hash="0" * 64,
        max_attempts=settings.citizen_challenge_max_attempts,
        expires_at=now + timedelta(seconds=settings.citizen_challenge_ttl_seconds),
        created_at=now,
    )
    challenge = challenge_stub.model_copy(
        update={
            "code_hash": hash_verification_challenge(
                code=code,
                challenge_id=str(challenge_stub.challenge_id),
                secret=signing_secret,
            )
        }
    )
    await challenge_repo.invalidate_active_for_subject(
        complaint_id=cleaned_id,
        originating_channel=record.originating_channel,
        channel_user_ref=provided_ref,
        invalidated_at=now,
    )
    await challenge_repo.create(challenge)

    outcome = await notification_service.dispatch_ephemeral_channel_message(
        recipient_channel=notif_channel,
        recipient_user_ref=provided_ref,
        subject=f"HackFusion Verification Code ({cleaned_id})",
        body=(
            f"Your single-use verification code for grievance {cleaned_id} is {code}. "
            f"It expires in {settings.citizen_challenge_ttl_seconds // 60} minutes."
        ),
        language=record.language,
        complaint_id=cleaned_id,
        metadata={
            "whatsapp_template_name": "grievance_status_update",
            "whatsapp_params": (cleaned_id, f"OTP:{code}"),
        },
    )
    if not outcome.accepted:
        await challenge_repo.invalidate_active_for_subject(
            complaint_id=cleaned_id,
            originating_channel=record.originating_channel,
            channel_user_ref=provided_ref,
            invalidated_at=now,
        )
        raise ServiceUnavailableError(
            "Unable to deliver citizen verification code via configured channel.",
            code="citizen_challenge_delivery_unavailable",
        )
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    await _record_citizen_auth_audit(
        audit_sink,
        complaint_id=cleaned_id,
        channel=record.originating_channel,
        channel_user_ref=provided_ref,
        action="citizen_challenge_issued",
        reason="Single-use citizen verification challenge dispatched via origin channel.",
        timestamp=now,
        challenge_id=str(challenge.challenge_id),
        request_id=req_id,
    )
    return CitizenChallengeResponse(
        challenge_id=challenge.challenge_id,
        complaint_id=cleaned_id,
        originating_channel=record.originating_channel,
        expires_in_seconds=settings.citizen_challenge_ttl_seconds,
        delivery_status="sent",
    )


@router.post("/citizen/session", response_model=AuthTokenResponse)
async def citizen_tracking_login(
    payload: CitizenTrackAuthRequest,
    request: Request,
    settings: Annotated[Settings, Depends(get_app_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    complaint_repo: Annotated[ComplaintRepository, Depends(get_complaint_repository)],
    challenge_repo: Annotated[
        CitizenChallengeRepository, Depends(get_citizen_challenge_repository)
    ],
    audit_sink: Annotated[AuditSink, Depends(get_audit_sink)],
) -> AuthTokenResponse:
    """Verify complaint ownership and single-use OTP, issuing a complaint-scoped token."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    signing_secret = _require_signing_secret(settings)
    cleaned_id, provided_ref, record = await _load_verified_complaint_subject(
        complaint_id=payload.complaint_id,
        originating_channel=payload.originating_channel,
        channel_user_ref=payload.channel_user_ref,
        complaint_repo=complaint_repo,
    )

    now = clock.now_utc()
    challenge = await challenge_repo.get_by_id(payload.challenge_id)
    if (
        challenge is None
        or challenge.complaint_id != cleaned_id
        or challenge.originating_channel != payload.originating_channel
        or not hmac.compare_digest(challenge.channel_user_ref, provided_ref)
        or challenge.consumed_at is not None
        or challenge.invalidated_at is not None
        or now >= challenge.expires_at
        or challenge.attempt_count >= challenge.max_attempts
    ):
        raise AuthenticationError(
            "Verification challenge is invalid, expired, or already used.",
            code="invalid_citizen_challenge",
        )

    if not verify_challenge_hash(
        code=payload.verification_code,
        challenge_id=str(challenge.challenge_id),
        expected_hash=challenge.code_hash,
        secret=signing_secret,
    ):
        updated_chal = await challenge_repo.increment_failed_attempt(
            challenge_id=challenge.challenge_id,
            max_attempts=challenge.max_attempts,
            attempted_at=now,
        )
        await _record_citizen_auth_audit(
            audit_sink,
            complaint_id=cleaned_id,
            channel=record.originating_channel,
            channel_user_ref=provided_ref,
            action="citizen_challenge_failed",
            reason="Citizen verification challenge code mismatch.",
            timestamp=now,
            challenge_id=str(challenge.challenge_id),
            request_id=req_id,
            extra_metadata={"attempt_count": updated_chal.attempt_count},
        )
        raise AuthenticationError(
            "Invalid verification code.",
            code="invalid_citizen_challenge",
        )

    consumed = await challenge_repo.mark_consumed(
        challenge_id=challenge.challenge_id,
        consumed_at=now,
    )
    if consumed is None:
        raise AuthenticationError(
            "Verification challenge has already been redeemed.",
            code="invalid_citizen_challenge",
        )

    scopes = ("complaints:read", "complaints:respond", "notifications:read")
    token = create_signed_token(
        actor_id=record.channel_user_ref,
        role=Role.STUDENT,
        signing_secret=signing_secret,
        issuer=settings.auth_issuer,
        ttl_seconds=settings.auth_token_ttl_seconds,
        now=now,
        is_confidential_masked=True,
        scopes=scopes,
        channel=record.originating_channel.value,
        channel_user_ref=record.channel_user_ref,
        scoped_complaint_id=cleaned_id,
    )
    await _record_citizen_auth_audit(
        audit_sink,
        complaint_id=cleaned_id,
        channel=record.originating_channel,
        channel_user_ref=provided_ref,
        action="citizen_session_verified",
        reason="Citizen verification challenge redeemed for scoped tracking session.",
        timestamp=now,
        challenge_id=str(challenge.challenge_id),
        request_id=req_id,
    )
    return AuthTokenResponse(
        access_token=token,
        expires_in=settings.auth_token_ttl_seconds,
        actor_id=record.channel_user_ref,
        role=Role.STUDENT,
        department_code=None,
        scopes=list(scopes),
    )
