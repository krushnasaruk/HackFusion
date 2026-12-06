"""Notification inbox and user preference management endpoints."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.api.dependencies import get_notification_service, require_roles
from app.core.security import ActorContext
from app.models.enums import Channel, NotificationChannel, Role
from app.notifications.service import UnifiedNotificationService
from app.schemas.phase8 import (
    NotificationListResponse,
    NotificationPreferencesResponse,
    NotificationPreferencesUpdateRequest,
    NotificationResponse,
)

router = APIRouter(prefix="/notifications", tags=["notifications"])


def _resolve_recipient_ref(actor: ActorContext) -> str:
    if actor.role == Role.STUDENT:
        return (actor.channel_user_ref or actor.actor_id).strip()
    return actor.actor_id


def _resolve_pref_channel(actor: ActorContext) -> Channel:
    if actor.channel:
        try:
            return Channel(actor.channel.strip().lower())
        except ValueError:
            pass
    return Channel.WEB


def _resolve_recipient_scope(
    actor: ActorContext,
) -> tuple[str, Channel | None, str | None, tuple[str, ...]]:
    if actor.role == Role.STUDENT:
        orig_ch: Channel | None = None
        if actor.channel:
            try:
                orig_ch = Channel(actor.channel.strip().lower())
            except ValueError:
                orig_ch = None
        return (
            (actor.channel_user_ref or actor.actor_id).strip(),
            orig_ch,
            actor.scoped_complaint_id,
            (),
        )
    extra_refs: list[str] = ["officer-queue"]
    if actor.role in {Role.SUPERVISOR, Role.ADMIN}:
        extra_refs.append("supervisor-queue")
    return actor.actor_id, None, None, tuple(extra_refs)


def _resolve_staff_department_scope(actor: ActorContext) -> str | None:
    if actor.role in {Role.OFFICER, Role.SUPERVISOR} and actor.department_code:
        return actor.department_code.strip().lower()
    return None


@router.get("", response_model=NotificationListResponse)
async def list_notifications(
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.STUDENT, Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    notification_service: Annotated[UnifiedNotificationService, Depends(get_notification_service)],
    channel: Annotated[NotificationChannel | None, Query()] = None,
    unread_only: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> NotificationListResponse:
    """List notifications scoped exclusively to the authenticated caller."""
    user_ref, orig_ch, scoped_cid, extra_refs = _resolve_recipient_scope(actor)
    items = await notification_service.list_for_user(
        user_ref=user_ref,
        channel=channel,
        unread_only=unread_only,
        originating_channel=orig_ch,
        scoped_complaint_id=scoped_cid,
        additional_refs=extra_refs,
        department_code=_resolve_staff_department_scope(actor),
        limit=limit,
        offset=offset,
    )
    unread = sum(1 for item in items if item.read_at is None)
    return NotificationListResponse(
        items=[NotificationResponse.from_record(r) for r in items],
        unread_count=unread,
    )


@router.post("/{notification_id}/read", response_model=NotificationResponse)
async def mark_notification_read(
    notification_id: UUID,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.STUDENT, Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    notification_service: Annotated[UnifiedNotificationService, Depends(get_notification_service)],
) -> NotificationResponse:
    """Mark an owned notification as read."""
    user_ref, orig_ch, scoped_cid, extra_refs = _resolve_recipient_scope(actor)
    updated = await notification_service.mark_read(
        notification_id=notification_id,
        user_ref=user_ref,
        originating_channel=orig_ch,
        scoped_complaint_id=scoped_cid,
        additional_refs=extra_refs,
        department_code=_resolve_staff_department_scope(actor),
    )
    return NotificationResponse.from_record(updated)


@router.get("/preferences", response_model=NotificationPreferencesResponse)
async def get_notification_preferences(
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.STUDENT, Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    notification_service: Annotated[UnifiedNotificationService, Depends(get_notification_service)],
) -> NotificationPreferencesResponse:
    """Retrieve caller notification preferences."""
    prefs = await notification_service.get_preferences(
        channel=_resolve_pref_channel(actor),
        user_ref=_resolve_recipient_ref(actor),
    )
    return NotificationPreferencesResponse.from_record(prefs)


@router.put("/preferences", response_model=NotificationPreferencesResponse)
async def update_notification_preferences(
    payload: NotificationPreferencesUpdateRequest,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.STUDENT, Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    notification_service: Annotated[UnifiedNotificationService, Depends(get_notification_service)],
) -> NotificationPreferencesResponse:
    """Persist updated notification channel and language preferences."""
    updated = await notification_service.update_preferences(
        channel=_resolve_pref_channel(actor),
        user_ref=_resolve_recipient_ref(actor),
        preferred_language=payload.preferred_language,
        in_app_enabled=payload.in_app_enabled,
        telegram_enabled=payload.telegram_enabled,
        whatsapp_enabled=payload.whatsapp_enabled,
        email_enabled=payload.email_enabled,
        sms_enabled=payload.sms_enabled,
    )
    return NotificationPreferencesResponse.from_record(updated)
