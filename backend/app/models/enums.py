"""Canonical enumerations shared across channels, services, and persistence."""

from __future__ import annotations

from enum import StrEnum


class Environment(StrEnum):
    """Runtime environment classification."""

    DEVELOPMENT = "development"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class Language(StrEnum):
    """Supported grievance intake and notification languages."""

    EN = "en"
    HI = "hi"
    MR = "mr"


class Channel(StrEnum):
    """Normalized intake and viewing channels sharing one backend."""

    TELEGRAM = "telegram"
    WHATSAPP = "whatsapp"
    WEB = "web"
    API = "api"


class Role(StrEnum):
    """Role-based access control roles across the platform."""

    STUDENT = "student"
    OFFICER = "officer"
    SUPERVISOR = "supervisor"
    ADMIN = "admin"
    AI_SYSTEM = "ai_system"


class ActorType(StrEnum):
    """Entity type recorded in immutable audit entries."""

    USER = "user"
    SYSTEM = "system"
    AI_SYSTEM = "ai_system"


class HealthStatus(StrEnum):
    """Standardized health and readiness probe status."""

    OK = "ok"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"


class UrgencyLevel(StrEnum):
    """Student-selected urgency preference (not an automatic policy decision)."""

    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class ComplaintStatus(StrEnum):
    """Lifecycle status of a submitted grievance."""

    AWAITING_REVIEW = "awaiting_review"
    UNDER_REVIEW = "under_review"
    CLARIFICATION_REQUESTED = "clarification_requested"
    RESOLUTION_PROPOSED = "resolution_proposed"
    RESOLVED = "resolved"
    REOPENED = "reopened"
    CLOSED = "closed"


class NotificationChannel(StrEnum):
    """Supported notification delivery channels."""

    IN_APP = "in_app"
    TELEGRAM = "telegram"
    WHATSAPP = "whatsapp"
    EMAIL = "email"
    SMS = "sms"


class NotificationEventType(StrEnum):
    """Standardized grievance lifecycle events triggering notifications."""

    COMPLAINT_REGISTERED = "complaint_registered"
    COMPLAINT_ASSIGNED = "complaint_assigned"
    STATUS_CHANGED = "status_changed"
    CLARIFICATION_REQUESTED = "clarification_requested"
    CLARIFICATION_RECEIVED = "clarification_received"
    SLA_WARNING = "sla_warning"
    ESCALATION = "escalation"
    RESOLUTION_PROPOSED = "resolution_proposed"
    RESOLUTION_CONFIRMED = "resolution_confirmed"
    RESOLUTION_DISPUTED = "resolution_disputed"
    COMPLAINT_REOPENED = "complaint_reopened"


class NotificationDeliveryStatus(StrEnum):
    """Notification delivery status tracking across channels."""

    PENDING = "pending"
    SENT = "sent"
    DELIVERED = "delivered"
    FAILED = "failed"
    SKIPPED = "skipped"
    READ = "read"


class CommunicationEntryType(StrEnum):
    """Types of officer/citizen communication entries attached to a grievance."""

    INTERNAL_NOTE = "internal_note"
    CLARIFICATION_REQUEST = "clarification_request"
    CLARIFICATION_RESPONSE = "clarification_response"
    RESOLUTION_PROPOSAL = "resolution_proposal"
    RESOLUTION_DISPUTE = "resolution_dispute"
    ESCALATION_NOTE = "escalation_note"


class CommunicationVisibility(StrEnum):
    """Strict visibility boundary separating internal staff notes from citizen view."""

    STAFF_ONLY = "staff_only"
    CITIZEN_VISIBLE = "citizen_visible"


class SentimentLabel(StrEnum):
    """Configurable non-authoritative sentiment indicator for staff dashboards."""

    POSITIVE = "positive"
    NEUTRAL = "neutral"
    NEGATIVE = "negative"
    URGENT_DISTRESSED = "urgent_distressed"


class WebhookDispatchStatus(StrEnum):
    """Delivery status for outbound department webhook notifications."""

    PENDING = "pending"
    DELIVERED = "delivered"
    FAILED = "failed"
    RETRY_SCHEDULED = "retry_scheduled"


class RoutingStatus(StrEnum):
    """Explicit routing and officer assignment readiness state on a grievance."""

    PENDING_ROUTING = "pending_routing"
    AWAITING_OFFICER = "awaiting_officer"
    ASSIGNED = "assigned"


class AssignmentSource(StrEnum):
    """Authoritative origin of an assignment transition."""

    AUTOMATIC_POLICY = "automatic_policy"
    AUTOMATIC_RECLASSIFICATION = "automatic_reclassification"
    MANUAL_SUPERVISOR = "manual_supervisor"
    MANUAL_OFFICER = "manual_officer"
    UNASSIGNED_FALLBACK = "unassigned_fallback"
    OFFICER_UNASSIGNED = "officer_unassigned"


class WebhookProcessingStatus(StrEnum):
    """Audit/idempotency status for processed inbound channel webhooks."""

    RECEIVED = "received"
    PROCESSED = "processed"
    FAILED = "failed"
    DUPLICATE = "duplicate"
