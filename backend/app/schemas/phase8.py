"""Pydantic HTTP request and response DTOs for Phase 8 portals, auth, notifications, and ops."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.core.security import mask_identifier
from app.models.audit import AuditEntry
from app.models.complaint import ComplaintRecord
from app.models.enums import (
    ActorType,
    Channel,
    CommunicationEntryType,
    CommunicationVisibility,
    ComplaintStatus,
    Language,
    NotificationChannel,
    NotificationDeliveryStatus,
    NotificationEventType,
    Role,
    UrgencyLevel,
)
from app.models.phase8 import (
    ComplaintCommunicationRecord,
    NotificationPreferenceRecord,
    NotificationRecord,
)
from app.schemas.historical import (
    DuplicateCheckResponse,
    HistoricalEvidenceResponse,
    IncidentResponse,
)
from app.schemas.policy import PolicyDecisionResponse
from app.schemas.prediction import ProactiveRecommendationResponse, SLAPredictionResponse
from app.services.complaint_workflow_service import (
    OfficerDashboardSummary,
    StaffComplaintDetail,
    StaffComplaintSummaryItem,
)


class StaffLoginRequest(BaseModel):
    """Credential payload authenticating authorized staff members in configured dev portals."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=2, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class DevLoginRequest(BaseModel):
    """Role to sign in as through the password-free development login."""

    model_config = ConfigDict(extra="forbid")

    role: Role


class CitizenChallengeRequest(BaseModel):
    """Request issuing a single-use channel verification challenge for citizen portal access."""

    model_config = ConfigDict(extra="forbid")

    complaint_id: str = Field(min_length=5, max_length=16)
    originating_channel: Channel
    channel_user_ref: str = Field(min_length=1, max_length=128)


class CitizenChallengeResponse(BaseModel):
    """Sanitized confirmation that a single-use OTP challenge was dispatched (no code exposed)."""

    challenge_id: UUID
    complaint_id: str
    originating_channel: Channel
    expires_in_seconds: int
    delivery_status: str


class CitizenTrackAuthRequest(BaseModel):
    """Verified single-use challenge proof issuing a citizen tracking session."""

    model_config = ConfigDict(extra="forbid")

    complaint_id: str = Field(min_length=5, max_length=16)
    originating_channel: Channel
    channel_user_ref: str = Field(min_length=1, max_length=128)
    challenge_id: UUID
    verification_code: str = Field(min_length=4, max_length=32)


class RealtimeTicketResponse(BaseModel):
    """Short-lived single-use opaque ticket for SSE/WebSocket connections."""

    ticket: str
    expires_in: int


class AuthTokenResponse(BaseModel):
    """Signed session bearer response without exposing secrets."""

    access_token: str
    token_type: str = "bearer"  # noqa: S105
    expires_in: int
    actor_id: str
    role: Role
    department_code: str | None = None
    scopes: list[str] = Field(default_factory=list)


class OfficerDashboardSummaryResponse(BaseModel):
    """Live backend KPI response powering the unified officer & supervisor dashboard."""

    total_complaints: int
    open_complaints: int
    pending_complaints: int
    resolved_complaints: int
    overdue_complaints: int
    high_risk_complaints: int
    active_incidents: int
    awaiting_human_review: int
    pending_recommendations: int
    reopened_complaints: int
    computed_at: datetime

    @classmethod
    def from_summary(cls, summary: OfficerDashboardSummary) -> OfficerDashboardSummaryResponse:
        return cls(
            total_complaints=summary.total_complaints,
            open_complaints=summary.open_complaints,
            pending_complaints=summary.pending_complaints,
            resolved_complaints=summary.resolved_complaints,
            overdue_complaints=summary.overdue_complaints,
            high_risk_complaints=summary.high_risk_complaints,
            active_incidents=summary.active_incidents,
            awaiting_human_review=summary.awaiting_human_review,
            pending_recommendations=summary.pending_recommendations,
            reopened_complaints=summary.reopened_complaints,
            computed_at=summary.computed_at,
        )


class ComplaintCommunicationResponse(BaseModel):
    """Serialized communication timeline entry respecting visibility boundaries."""

    id: UUID
    complaint_id: str
    entry_type: CommunicationEntryType
    visibility: CommunicationVisibility
    author_actor_type: ActorType
    author_actor_id: str
    body: str
    created_at: datetime

    @classmethod
    def from_record(cls, rec: ComplaintCommunicationRecord) -> ComplaintCommunicationResponse:
        return cls(
            id=rec.id,
            complaint_id=rec.complaint_id,
            entry_type=rec.entry_type,
            visibility=rec.visibility,
            author_actor_type=rec.author_actor_type,
            author_actor_id=rec.author_actor_id,
            body=rec.body,
            created_at=rec.created_at,
        )


class StaffComplaintListItemResponse(BaseModel):
    """Staff queue table item masking sensitive identity exposure."""

    complaint_id: str
    originating_channel: Channel
    masked_reporter_ref: str
    language: Language
    category_code: str
    category_label: str
    location: str
    urgency: UrgencyLevel
    status: ComplaintStatus
    is_sensitive: bool
    requires_human_review: bool
    requires_identity_hiding: bool
    assigned_department_code: str | None = None
    assigned_officer_id: str | None = None
    incident_id: str | None = None
    sla_risk_level: str | None = None
    sla_breach_probability: float | None = None
    is_already_overdue: bool
    dispute_count: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_item(cls, item: StaffComplaintSummaryItem) -> StaffComplaintListItemResponse:
        rec = item.record
        return cls(
            complaint_id=rec.complaint_id,
            originating_channel=rec.originating_channel,
            masked_reporter_ref=item.masked_reporter_ref,
            language=rec.language,
            category_code=rec.category_code,
            category_label=rec.category_label,
            location=rec.location,
            urgency=rec.urgency,
            status=rec.status,
            is_sensitive=item.is_sensitive,
            requires_human_review=item.requires_human_review,
            requires_identity_hiding=item.requires_identity_hiding,
            assigned_department_code=item.assigned_department_code,
            assigned_officer_id=item.assigned_officer_id,
            incident_id=item.incident_id,
            sla_risk_level=item.sla_risk_level,
            sla_breach_probability=item.sla_breach_probability,
            is_already_overdue=item.is_already_overdue,
            dispute_count=rec.dispute_count,
            created_at=rec.created_at,
            updated_at=rec.updated_at,
        )


class StaffComplaintListResponse(BaseModel):
    """Paginated staff complaint management queue response."""

    items: list[StaffComplaintListItemResponse]
    limit: int
    offset: int


class AuditEntryResponse(BaseModel):
    """Sanitized audit trail entry."""

    audit_id: UUID
    complaint_id: str | None = None
    actor_type: ActorType
    actor_id: str
    action: str
    timestamp: datetime
    reason: str | None = None
    component_id: str | None = None
    confidence: float | None = None
    request_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_entry(cls, entry: AuditEntry) -> AuditEntryResponse:
        return cls(**entry.model_dump())


class StaffComplaintDetailResponse(BaseModel):
    """Full authorized officer workspace view of a grievance."""

    complaint_id: str
    originating_channel: Channel
    masked_reporter_ref: str
    language: Language
    category_code: str
    category_label: str
    description: str
    location: str
    urgency: UrgencyLevel
    status: ComplaintStatus
    assigned_department_code: str | None = None
    assigned_officer_id: str | None = None
    assigned_at: datetime | None = None
    resolution_summary: str | None = None
    resolution_proposed_by: str | None = None
    resolution_proposed_at: datetime | None = None
    citizen_resolution_confirmed_at: datetime | None = None
    dispute_count: int
    last_disputed_at: datetime | None = None
    last_dispute_reason: str | None = None
    created_at: datetime
    updated_at: datetime
    policy_decisions: list[PolicyDecisionResponse] = Field(default_factory=list)
    communications: list[ComplaintCommunicationResponse] = Field(default_factory=list)
    audit_entries: list[AuditEntryResponse] = Field(default_factory=list)
    sla_prediction: SLAPredictionResponse | None = None
    historical_evidence: HistoricalEvidenceResponse | None = None
    related_candidates: DuplicateCheckResponse | None = None
    incidents: list[IncidentResponse] = Field(default_factory=list)
    recommendations: list[ProactiveRecommendationResponse] = Field(default_factory=list)

    @classmethod
    def from_detail(cls, detail: StaffComplaintDetail) -> StaffComplaintDetailResponse:
        rec = detail.record
        hist_ev = None
        if detail.historical_evidence is not None:
            hist_ev = HistoricalEvidenceResponse.from_package(detail.historical_evidence)
        return cls(
            complaint_id=rec.complaint_id,
            originating_channel=rec.originating_channel,
            masked_reporter_ref=detail.masked_reporter_ref,
            language=rec.language,
            category_code=rec.category_code,
            category_label=rec.category_label,
            description=rec.description,
            location=rec.location,
            urgency=rec.urgency,
            status=rec.status,
            assigned_department_code=rec.assigned_department_code,
            assigned_officer_id=rec.assigned_officer_id,
            assigned_at=rec.assigned_at,
            resolution_summary=rec.resolution_summary,
            resolution_proposed_by=rec.resolution_proposed_by,
            resolution_proposed_at=rec.resolution_proposed_at,
            citizen_resolution_confirmed_at=rec.citizen_resolution_confirmed_at,
            dispute_count=rec.dispute_count,
            last_disputed_at=rec.last_disputed_at,
            last_dispute_reason=rec.last_dispute_reason,
            created_at=rec.created_at,
            updated_at=rec.updated_at,
            policy_decisions=[
                PolicyDecisionResponse.from_decision(
                    d.model_copy(
                        update={"requested_by_actor_id": mask_identifier(d.requested_by_actor_id)}
                    )
                    if d.identity_hiding_required
                    else d
                )
                for d in detail.policy_decisions
            ],
            communications=[
                ComplaintCommunicationResponse.from_record(c) for c in detail.communications
            ],
            audit_entries=[AuditEntryResponse.from_entry(a) for a in detail.audit_entries],
            sla_prediction=(
                SLAPredictionResponse.from_record(detail.sla_prediction)
                if detail.sla_prediction is not None
                else None
            ),
            historical_evidence=hist_ev,
            related_candidates=detail.related_candidates,
            incidents=[IncidentResponse.from_record(i) for i in detail.incidents],
            recommendations=[
                ProactiveRecommendationResponse.from_record(r) for r in detail.recommendations
            ],
        )


class AssignComplaintRequest(BaseModel):
    """Officer/supervisor request assigning department and/or officer."""

    model_config = ConfigDict(extra="forbid")

    department_code: str = Field(min_length=2, max_length=64)
    officer_id: str | None = Field(default=None, max_length=128)
    reason: str = Field(default="Assigned by authorized officer.", min_length=3, max_length=500)


class ChangeComplaintStatusRequest(BaseModel):
    """Authorized staff request advancing complaint status."""

    model_config = ConfigDict(extra="forbid")

    status: ComplaintStatus
    reason: str = Field(min_length=3, max_length=500)


class InternalNoteRequest(BaseModel):
    """Staff-only internal review note payload."""

    model_config = ConfigDict(extra="forbid")

    body: str = Field(min_length=3, max_length=3000)


class RequestClarificationRequest(BaseModel):
    """Officer clarification prompt sent to complaint submitter."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=5, max_length=2000)


class ProposeResolutionRequest(BaseModel):
    """Officer resolution summary awaiting citizen confirmation or dispute."""

    model_config = ConfigDict(extra="forbid")

    resolution_summary: str = Field(min_length=5, max_length=3000)


class EscalateComplaintRequest(BaseModel):
    """Officer escalation payload raising complaint for supervisor attention."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=5, max_length=2000)


class CitizenComplaintSummaryItem(BaseModel):
    """Citizen-safe tracking list row without confidential staff or department internals."""

    complaint_id: str
    originating_channel: Channel
    language: Language
    category_code: str
    category_label: str
    location: str
    urgency: UrgencyLevel
    status: ComplaintStatus
    resolution_summary: str | None = None
    dispute_count: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_record(cls, rec: ComplaintRecord) -> CitizenComplaintSummaryItem:
        return cls(
            complaint_id=rec.complaint_id,
            originating_channel=rec.originating_channel,
            language=rec.language,
            category_code=rec.category_code,
            category_label=rec.category_label,
            location=rec.location,
            urgency=rec.urgency,
            status=rec.status,
            resolution_summary=rec.resolution_summary,
            dispute_count=rec.dispute_count,
            created_at=rec.created_at,
            updated_at=rec.updated_at,
        )


class CitizenComplaintListResponse(BaseModel):
    """Citizen's own grievance collection."""

    items: list[CitizenComplaintSummaryItem]


class CitizenComplaintDetailResponse(BaseModel):
    """Strict citizen view exposing permitted updates and citizen_visible communications only."""

    complaint_id: str
    originating_channel: Channel
    language: Language
    category_code: str
    category_label: str
    description: str
    location: str
    urgency: UrgencyLevel
    status: ComplaintStatus
    resolution_summary: str | None = None
    resolution_proposed_at: datetime | None = None
    citizen_resolution_confirmed_at: datetime | None = None
    dispute_count: int
    last_disputed_at: datetime | None = None
    last_dispute_reason: str | None = None
    created_at: datetime
    updated_at: datetime
    updates: list[ComplaintCommunicationResponse] = Field(default_factory=list)

    @classmethod
    def from_pair(
        cls,
        rec: ComplaintRecord,
        updates: tuple[ComplaintCommunicationRecord, ...],
    ) -> CitizenComplaintDetailResponse:
        return cls(
            complaint_id=rec.complaint_id,
            originating_channel=rec.originating_channel,
            language=rec.language,
            category_code=rec.category_code,
            category_label=rec.category_label,
            description=rec.description,
            location=rec.location,
            urgency=rec.urgency,
            status=rec.status,
            resolution_summary=rec.resolution_summary,
            resolution_proposed_at=rec.resolution_proposed_at,
            citizen_resolution_confirmed_at=rec.citizen_resolution_confirmed_at,
            dispute_count=rec.dispute_count,
            last_disputed_at=rec.last_disputed_at,
            last_dispute_reason=rec.last_dispute_reason,
            created_at=rec.created_at,
            updated_at=rec.updated_at,
            updates=[ComplaintCommunicationResponse.from_record(u) for u in updates],
        )


class CitizenClarificationSubmitRequest(BaseModel):
    """Citizen response to a pending clarification request."""

    model_config = ConfigDict(extra="forbid")

    response_text: str = Field(min_length=2, max_length=2000)


class CitizenDisputeResolutionRequest(BaseModel):
    """Citizen reason disputing a proposed/resolved resolution to reopen grievance."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=5, max_length=2000)


class NotificationResponse(BaseModel):
    """Privacy-aware notification inbox entry masking raw recipient handles."""

    notification_id: UUID
    complaint_id: str | None = None
    recipient_channel: NotificationChannel
    recipient_masked: str
    event_type: NotificationEventType
    template_key: str
    language: Language
    subject: str
    body: str
    is_sensitive_redacted: bool
    delivery_status: NotificationDeliveryStatus
    attempt_count: int
    last_error_code: str | None = None
    read_at: datetime | None = None
    sent_at: datetime | None = None
    created_at: datetime

    @classmethod
    def from_record(cls, rec: NotificationRecord) -> NotificationResponse:
        return cls(
            notification_id=rec.notification_id,
            complaint_id=rec.complaint_id,
            recipient_channel=rec.recipient_channel,
            recipient_masked=mask_identifier(rec.recipient_user_ref),
            event_type=rec.event_type,
            template_key=rec.template_key,
            language=rec.language,
            subject=rec.subject,
            body=rec.body,
            is_sensitive_redacted=rec.is_sensitive_redacted,
            delivery_status=rec.delivery_status,
            attempt_count=rec.attempt_count,
            last_error_code=rec.last_error_code,
            read_at=rec.read_at,
            sent_at=rec.sent_at,
            created_at=rec.created_at,
        )


class NotificationListResponse(BaseModel):
    """Caller's notification inbox list."""

    items: list[NotificationResponse]
    unread_count: int


class NotificationPreferencesResponse(BaseModel):
    """Current caller notification channel preferences."""

    channel: Channel
    preferred_language: Language
    in_app_enabled: bool
    telegram_enabled: bool
    whatsapp_enabled: bool
    email_enabled: bool
    sms_enabled: bool
    updated_at: datetime

    @classmethod
    def from_record(cls, rec: NotificationPreferenceRecord) -> NotificationPreferencesResponse:
        return cls(
            channel=rec.channel,
            preferred_language=rec.preferred_language,
            in_app_enabled=rec.in_app_enabled,
            telegram_enabled=rec.telegram_enabled,
            whatsapp_enabled=rec.whatsapp_enabled,
            email_enabled=rec.email_enabled,
            sms_enabled=rec.sms_enabled,
            updated_at=rec.updated_at,
        )


class NotificationPreferencesUpdateRequest(BaseModel):
    """Update notification channel preferences."""

    model_config = ConfigDict(extra="forbid")

    preferred_language: Language = Language.EN
    in_app_enabled: bool = True
    telegram_enabled: bool = True
    whatsapp_enabled: bool = True
    email_enabled: bool = False
    sms_enabled: bool = False


class OperationalStatusResponse(BaseModel):
    """Sanitized operational telemetry & provider readiness summary (supervisor/admin only)."""

    environment: str
    database_status: str
    database_backend: str
    ai_provider: str
    embedding_provider: str
    telegram_configured: bool
    whatsapp_provider: str
    whatsapp_configured: bool
    langfuse_enabled: bool
    langfuse_configured: bool
    notifications_enabled: bool
    rate_limit_enabled: bool
    failed_notifications_persisted: int
    failed_webhooks_persisted: int
    telemetry: dict[str, Any]
    readiness_warnings: list[str]
    checked_at: datetime
