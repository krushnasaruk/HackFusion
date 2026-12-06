"""Channel-independent notification service, multilingual templates, and adapters."""

from app.notifications.channels import (
    ChannelDeliveryOutcome,
    EmailNotificationSender,
    ExternalNotificationSender,
    InAppNotificationSender,
    SMSNotificationSender,
    TelegramNotificationSender,
    WhatsAppNotificationSender,
)
from app.notifications.service import UnifiedNotificationService
from app.notifications.templates import render_notification_template

__all__ = [
    "ChannelDeliveryOutcome",
    "EmailNotificationSender",
    "ExternalNotificationSender",
    "InAppNotificationSender",
    "SMSNotificationSender",
    "TelegramNotificationSender",
    "UnifiedNotificationService",
    "WhatsAppNotificationSender",
    "render_notification_template",
]
