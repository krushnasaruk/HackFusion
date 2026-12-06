"""Channel-independent unified notification service with preferences, retry, and privacy."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from app.core.config import Settings
from app.core.logging import APP_LOGGER_NAME
from app.core.security import mask_identifier
from app.interfaces.audit import AuditSink
from app.interfaces.clock import Clock
from app.interfaces.master_data import MasterDataRepository
from app.interfaces.phase8 import NotificationRepository
from app.interfaces.policy import PolicyRepository
from app.models.audit import AuditEntry
from app.models.enums import (
    ActorType,
    Channel,
    Language,
    NotificationChannel,
    NotificationDeliveryStatus,
    NotificationEventType,
    Role,
)
from app.models.phase8 import NotificationPreferenceRecord, NotificationRecord
from app.notifications.channels import (
    ChannelDeliveryOutcome,
    ExternalNotificationSender,
    InAppNotificationSender,
)
from app.notifications.templates import render_notification_template
from app.realtime.broker import RealtimeEventBroker

_notif_logger = logging.getLogger(f"{APP_LOGGER_NAME}.notifications")


class UnifiedNotificationService:
    """Central notification coordinator supporting multi-channel dispatch and privacy."""

    def __init__(
        self,
        *,
        repository: NotificationRepository,
        audit_sink: AuditSink,
        clock: Clock,
        settings: Settings,
        senders: dict[NotificationChannel, ExternalNotificationSender] | None = None,
        policy_repository: PolicyRepository | None = None,
        master_data_repository: MasterDataRepository | None = None,
        realtime_broker: RealtimeEventBroker | None = None,
        on_failure_callback: object | None = None,
    ) -> None:
        self._repo = repository
        self._audit = audit_sink
        self._clock = clock
        self._settings = settings
        self._senders: dict[NotificationChannel, ExternalNotificationSender] = senders or {
            NotificationChannel.IN_APP: InAppNotificationSender(),
        }
        self._policy_repo = policy_repository
        self._master_repo = master_data_repository
        self._realtime = realtime_broker
        self._on_failure = on_failure_callback

    async def is_complaint_sensitive(
        self,
        *,
        complaint_id: str | None,
        category_code: str | None = None,
    ) -> bool:
        """Determine conservatively whether complaint content must be notification-redacted."""
        if complaint_id and self._policy_repo is not None:
            decisions = await self._policy_repo.list_decisions_for_complaint(complaint_id, limit=1)
            if decisions and (decisions[0].sensitive or decisions[0].identity_hiding_required):
                return True
        if category_code and self._master_repo is not None:
            rows = await self._master_repo.list_by_category_code(category_code, active_only=True)
            if any(row.is_sensitive or row.requires_identity_hiding for row in rows):
                return True
        return False

    async def notify_event(
        self,
        *,
        event_type: NotificationEventType,
        recipient_user_ref: str,
        originating_channel: Channel,
        complaint_id: str | None = None,
        category_code: str | None = None,
        language: Language = Language.EN,
        status_label: str | None = None,
        detail_summary: str | None = None,
        department_code: str | None = None,
        idempotency_prefix: str | None = None,
        target_channels: Sequence[NotificationChannel] | None = None,
        force_sensitive_redaction: bool = False,
        request_id: str | None = None,
    ) -> tuple[NotificationRecord, ...]:
        """Render, check preferences/sensitivity, dispatch with retry, audit, and stream."""
        if not self._settings.notifications_enabled:
            return ()

        prefs = await self._repo.get_preferences(
            channel=originating_channel,
            user_ref=recipient_user_ref,
        )
        effective_lang = prefs.preferred_language if prefs is not None else language
        is_sensitive = force_sensitive_redaction or await self.is_complaint_sensitive(
            complaint_id=complaint_id,
            category_code=category_code,
        )

        rendered = render_notification_template(
            event_type=event_type,
            language=effective_lang,
            complaint_id=complaint_id,
            status_label=status_label,
            detail_summary=detail_summary,
            department_code=department_code,
            is_sensitive=is_sensitive,
        )

        channels_to_try = list(
            target_channels
            or self._resolve_default_channels(originating_channel=originating_channel, prefs=prefs)
        )
        results: list[NotificationRecord] = []
        now = self._clock.now_utc()

        for notif_channel in channels_to_try:
            if not self._is_channel_enabled_by_prefs(notif_channel, prefs):
                continue

            idem_key = f"{idempotency_prefix}:{notif_channel.value}" if idempotency_prefix else None
            record = NotificationRecord(
                notification_id=uuid4(),
                complaint_id=complaint_id,
                recipient_channel=notif_channel,
                recipient_user_ref=recipient_user_ref,
                event_type=event_type,
                template_key=rendered.template_key,
                language=effective_lang,
                subject=rendered.subject,
                body=rendered.body,
                is_sensitive_redacted=rendered.is_sensitive_redacted,
                delivery_status=NotificationDeliveryStatus.PENDING,
                attempt_count=0,
                max_attempts=self._settings.notification_max_retries + 1,
                idempotency_key=idem_key,
                metadata={
                    "originating_channel": originating_channel.value,
                    **(
                        {"department_code": department_code.strip().lower()}
                        if department_code
                        else {}
                    ),
                    "whatsapp_template_name": rendered.whatsapp_template_name,
                    "whatsapp_params": list(rendered.whatsapp_params),
                },
                created_at=now,
                updated_at=now,
            )
            persisted = await self._repo.create(record)
            if persisted.delivery_status not in {
                NotificationDeliveryStatus.PENDING,
                NotificationDeliveryStatus.FAILED,
            }:
                results.append(persisted)
                continue

            delivered = await self._deliver_with_retries(
                persisted,
                request_id=request_id,
                max_inline_attempts=1,
            )
            results.append(delivered)

        return tuple(results)

    async def _deliver_with_retries(
        self,
        record: NotificationRecord,
        *,
        request_id: str | None = None,
        max_inline_attempts: int | None = None,
    ) -> NotificationRecord:
        sender = self._senders.get(record.recipient_channel)
        if sender is None:
            updated = await self._repo.update_delivery(
                notification_id=record.notification_id,
                status=NotificationDeliveryStatus.SKIPPED,
                attempt_count=record.attempt_count,
                provider_message_id=None,
                last_error_code="channel_sender_unregistered",
                last_error_detail="No active transport adapter is registered for channel.",
                sent_at=None,
                updated_at=self._clock.now_utc(),
            )
            return updated

        current = record
        cap = (
            min(current.max_attempts, current.attempt_count + max_inline_attempts)
            if max_inline_attempts is not None
            else current.max_attempts
        )
        while current.attempt_count < cap:
            attempt_no = current.attempt_count + 1
            outcome = await sender.send(current)
            now = self._clock.now_utc()

            if outcome.accepted:
                current = await self._repo.update_delivery(
                    notification_id=current.notification_id,
                    status=NotificationDeliveryStatus.SENT,
                    attempt_count=attempt_no,
                    provider_message_id=outcome.provider_message_id,
                    last_error_code=None,
                    last_error_detail=None,
                    sent_at=now,
                    updated_at=now,
                )
                await self._audit_delivery(current, request_id=request_id)
                await self._publish_realtime(current)
                return current

            if outcome.skipped:
                current = await self._repo.update_delivery(
                    notification_id=current.notification_id,
                    status=NotificationDeliveryStatus.SKIPPED,
                    attempt_count=attempt_no,
                    provider_message_id=None,
                    last_error_code=outcome.error_code,
                    last_error_detail=outcome.error_detail,
                    sent_at=None,
                    updated_at=now,
                )
                return current

            backoff_at: datetime | None = None
            if outcome.retryable and attempt_no < current.max_attempts:
                backoff_seconds = 0 if attempt_no == 1 else 30 * (2 ** (attempt_no - 2))
                backoff_at = now + timedelta(seconds=backoff_seconds)
            current = await self._repo.update_delivery(
                notification_id=current.notification_id,
                status=NotificationDeliveryStatus.FAILED,
                attempt_count=attempt_no,
                provider_message_id=None,
                last_error_code=outcome.error_code,
                last_error_detail=outcome.error_detail,
                sent_at=None,
                updated_at=now,
                next_retry_at=backoff_at,
            )
            if not outcome.retryable:
                break

        _notif_logger.warning(
            "Notification delivery failed after retries",
            extra={
                "context": {
                    "notification_id": str(current.notification_id),
                    "channel": current.recipient_channel.value,
                    "recipient_masked": mask_identifier(current.recipient_user_ref),
                    "error_code": current.last_error_code,
                }
            },
        )
        if callable(self._on_failure):
            self._on_failure(current.last_error_code or "notification_delivery_failed")
        await self._audit_delivery(current, request_id=request_id)
        return current

    async def retry_pending_notifications(self, *, limit: int = 50) -> int:
        """Retry eligible due pending or failed notifications in background sweep."""
        now = self._clock.now_utc()
        candidates = await self._repo.list_retryable(limit=limit, due_before=now)
        retried = 0
        for rec in candidates:
            updated = await self._deliver_with_retries(rec, max_inline_attempts=1)
            if (
                updated.attempt_count > rec.attempt_count
                and updated.delivery_status == NotificationDeliveryStatus.SENT
            ):
                retried += 1
        return retried

    async def list_for_user(
        self,
        *,
        user_ref: str,
        channel: NotificationChannel | None = None,
        unread_only: bool = False,
        originating_channel: Channel | None = None,
        scoped_complaint_id: str | None = None,
        additional_refs: Sequence[str] = (),
        department_code: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Sequence[NotificationRecord]:
        """List notifications strictly owned by user_ref within authorized scope."""
        return await self._repo.list_for_recipient(
            recipient_user_ref=user_ref,
            recipient_channel=channel,
            unread_only=unread_only,
            originating_channel=originating_channel,
            scoped_complaint_id=scoped_complaint_id,
            additional_refs=additional_refs,
            department_code=department_code,
            limit=limit,
            offset=offset,
        )

    async def mark_read(
        self,
        *,
        notification_id: UUID,
        user_ref: str,
        originating_channel: Channel | None = None,
        scoped_complaint_id: str | None = None,
        additional_refs: Sequence[str] = (),
        department_code: str | None = None,
    ) -> NotificationRecord:
        """Mark an owned notification as read within authorized scope."""
        return await self._repo.mark_read(
            notification_id=notification_id,
            recipient_user_ref=user_ref,
            read_at=self._clock.now_utc(),
            originating_channel=originating_channel,
            scoped_complaint_id=scoped_complaint_id,
            additional_refs=additional_refs,
            department_code=department_code,
        )

    async def get_preferences(
        self,
        *,
        channel: Channel,
        user_ref: str,
    ) -> NotificationPreferenceRecord:
        """Return stored preferences or sensible privacy-first defaults."""
        existing = await self._repo.get_preferences(channel=channel, user_ref=user_ref)
        if existing is not None:
            return existing
        return NotificationPreferenceRecord(
            channel=channel,
            user_ref=user_ref,
            preferred_language=Language.EN,
            in_app_enabled=True,
            telegram_enabled=True,
            whatsapp_enabled=True,
            email_enabled=False,
            sms_enabled=False,
            updated_at=self._clock.now_utc(),
        )

    async def update_preferences(
        self,
        *,
        channel: Channel,
        user_ref: str,
        preferred_language: Language,
        in_app_enabled: bool,
        telegram_enabled: bool,
        whatsapp_enabled: bool,
        email_enabled: bool,
        sms_enabled: bool,
    ) -> NotificationPreferenceRecord:
        """Persist updated notification preferences for a user."""
        record = NotificationPreferenceRecord(
            channel=channel,
            user_ref=user_ref,
            preferred_language=preferred_language,
            in_app_enabled=in_app_enabled,
            telegram_enabled=telegram_enabled,
            whatsapp_enabled=whatsapp_enabled,
            email_enabled=email_enabled,
            sms_enabled=sms_enabled,
            updated_at=self._clock.now_utc(),
        )
        return await self._repo.upsert_preferences(record)

    @staticmethod
    def _resolve_default_channels(
        *,
        originating_channel: Channel,
        prefs: NotificationPreferenceRecord | None,
    ) -> tuple[NotificationChannel, ...]:
        channels: list[NotificationChannel] = [NotificationChannel.IN_APP]
        if originating_channel == Channel.TELEGRAM:
            channels.append(NotificationChannel.TELEGRAM)
        elif originating_channel == Channel.WHATSAPP:
            channels.append(NotificationChannel.WHATSAPP)
        if prefs is not None:
            if prefs.telegram_enabled and NotificationChannel.TELEGRAM not in channels:
                channels.append(NotificationChannel.TELEGRAM)
            if prefs.whatsapp_enabled and NotificationChannel.WHATSAPP not in channels:
                channels.append(NotificationChannel.WHATSAPP)
            if prefs.email_enabled and NotificationChannel.EMAIL not in channels:
                channels.append(NotificationChannel.EMAIL)
            if prefs.sms_enabled and NotificationChannel.SMS not in channels:
                channels.append(NotificationChannel.SMS)
        return tuple(channels)

    @staticmethod
    def _is_channel_enabled_by_prefs(
        notif_channel: NotificationChannel,
        prefs: NotificationPreferenceRecord | None,
    ) -> bool:
        if prefs is None:
            return notif_channel in {
                NotificationChannel.IN_APP,
                NotificationChannel.TELEGRAM,
                NotificationChannel.WHATSAPP,
            }
        return {
            NotificationChannel.IN_APP: prefs.in_app_enabled,
            NotificationChannel.TELEGRAM: prefs.telegram_enabled,
            NotificationChannel.WHATSAPP: prefs.whatsapp_enabled,
            NotificationChannel.EMAIL: prefs.email_enabled,
            NotificationChannel.SMS: prefs.sms_enabled,
        }[notif_channel]

    async def _audit_delivery(
        self,
        record: NotificationRecord,
        *,
        request_id: str | None,
    ) -> None:
        await self._audit.record(
            AuditEntry(
                complaint_id=record.complaint_id,
                actor_type=ActorType.SYSTEM,
                actor_id="unified_notification_service",
                action=(
                    "notification_sent"
                    if record.delivery_status == NotificationDeliveryStatus.SENT
                    else "notification_failed"
                ),
                timestamp=self._clock.now_utc(),
                component_id="unified_notification_service",
                reason=(
                    f"Notification event {record.event_type.value}: {record.delivery_status.value}."
                ),
                request_id=request_id,
                metadata={
                    "notification_id": str(record.notification_id),
                    "channel": record.recipient_channel.value,
                    "event_type": record.event_type.value,
                    "delivery_status": record.delivery_status.value,
                    "is_sensitive_redacted": record.is_sensitive_redacted,
                    "recipient_masked": mask_identifier(record.recipient_user_ref),
                },
            )
        )

    async def dispatch_ephemeral_channel_message(
        self,
        *,
        recipient_channel: NotificationChannel,
        recipient_user_ref: str,
        subject: str,
        body: str,
        language: Language = Language.EN,
        complaint_id: str | None = None,
        metadata: dict[str, object] | None = None,
    ) -> ChannelDeliveryOutcome:
        """Send an unpersisted out-of-band verification message through an active channel."""
        sender = self._senders.get(recipient_channel)
        if sender is None:
            return ChannelDeliveryOutcome(
                accepted=False,
                skipped=True,
                error_code="notification_channel_not_configured",
                error_detail=f"Channel '{recipient_channel.value}' sender is not configured.",
                retryable=False,
            )
        now = self._clock.now_utc()
        transient = NotificationRecord(
            complaint_id=complaint_id,
            recipient_channel=recipient_channel,
            recipient_user_ref=recipient_user_ref,
            event_type=NotificationEventType.STATUS_CHANGED,
            template_key="citizen_verification_challenge",
            language=language,
            subject=subject,
            body=body,
            is_sensitive_redacted=True,
            delivery_status=NotificationDeliveryStatus.PENDING,
            attempt_count=0,
            max_attempts=1,
            metadata=metadata or {},
            created_at=now,
            updated_at=now,
        )
        return await sender.send(transient)

    async def _publish_realtime(self, record: NotificationRecord) -> None:
        if self._realtime is None:
            return
        raw_dept = record.metadata.get("department_code")
        dept_code = (
            str(raw_dept).strip().lower() if isinstance(raw_dept, str) and raw_dept else None
        )
        raw_ch = record.metadata.get("originating_channel")
        orig_channel: Channel | None = None
        if isinstance(raw_ch, str) and raw_ch.strip():
            try:
                orig_channel = Channel(raw_ch.strip().lower())
            except ValueError:
                orig_channel = None
        await self._realtime.publish(
            event_type="notification.updated",
            complaint_id=record.complaint_id,
            department_code=dept_code,
            originating_channel=orig_channel,
            target_roles=(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN, Role.STUDENT),
            target_actor_ids=(record.recipient_user_ref,),
            payload={
                "notification_id": str(record.notification_id),
                "event_type": record.event_type.value,
                "channel": record.recipient_channel.value,
                "delivery_status": record.delivery_status.value,
                "is_sensitive_redacted": record.is_sensitive_redacted,
            },
        )
