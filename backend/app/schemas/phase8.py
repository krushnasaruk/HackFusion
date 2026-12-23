"""Pydantic HTTP request and response DTOs for Phase 8 portals, auth, notifications, and ops."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.core.security import mask_identifier
from app.models.assignment import (
    ComplaintAssignmentRecord,
    DepartmentOfficerRecord,
    DepartmentWorkloadSummary,
    OfficerWorkloadSummary,
)
from app.models.audit import AuditEntry
from app.models.complaint import ComplaintRecord
from app.models.enums import (
    ActorType,
    AssignmentSource,
    Channel,
    CommunicationEntryType,
    CommunicationVisibility,
    ComplaintStatus,
    Language,
    NotificationChannel,
    NotificationDeliveryStatus,
    NotificationEventType,
    Role,
    RoutingStatus,
    SentimentLabel,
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


class DemoDepartmentAuthRequest(BaseModel):
    """Non-production demo mode department selector issuing a real scoped JWT."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["officer", "supervisor", "admin"] = "officer"
    department_code: str | None = Field(default=None, max_length=64)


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
    routing_status: RoutingStatus = RoutingStatus.PENDING_ROUTING
    routing_failure_reason: str | None = None
    version: int = 1
    incident_id: str | None = None
    sla_risk_level: str | None = None
    sla_breach_probability: float | None = None
    is_already_overdue: bool
    dispute_count: int
    sentiment_label: SentimentLabel | None = None
    sentiment_confidence: float | None = None
    sentiment_provider: str | None = None
    sentiment_analyzed_at: datetime | None = None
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
            routing_status=rec.routing_status,
            routing_failure_reason=rec.routing_failure_reason,
            version=rec.version,
            incident_id=item.incident_id,
            sla_risk_level=item.sla_risk_level,
            sla_breach_probability=item.sla_breach_probability,
            is_already_overdue=item.is_already_overdue,
            dispute_count=rec.dispute_count,
            sentiment_label=rec.sentiment_label,
            sentiment_confidence=rec.sentiment_confidence,
            sentiment_provider=rec.sentiment_provider,
            sentiment_analyzed_at=rec.sentiment_analyzed_at,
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
    routing_status: RoutingStatus = RoutingStatus.PENDING_ROUTING
    routing_failure_reason: str | None = None
    version: int = 1
    resolution_summary: str | None = None
    resolution_proposed_by: str | None = None
    resolution_proposed_at: datetime | None = None
    citizen_resolution_confirmed_at: datetime | None = None
    dispute_count: int
    last_disputed_at: datetime | None = None
    last_dispute_reason: str | None = None
    sentiment_label: SentimentLabel | None = None
    sentiment_confidence: float | None = None
    sentiment_provider: str | None = None
    sentiment_analyzed_at: datetime | None = None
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
    assignment_history: list[ComplaintAssignmentResponse] = Field(default_factory=list)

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
            routing_status=rec.routing_status,
            routing_failure_reason=rec.routing_failure_reason,
            version=rec.version,
            resolution_summary=rec.resolution_summary,
            resolution_proposed_by=rec.resolution_proposed_by,
            resolution_proposed_at=rec.resolution_proposed_at,
            citizen_resolution_confirmed_at=rec.citizen_resolution_confirmed_at,
            dispute_count=rec.dispute_count,
            last_disputed_at=rec.last_disputed_at,
            last_dispute_reason=rec.last_dispute_reason,
            sentiment_label=rec.sentiment_label,
            sentiment_confidence=rec.sentiment_confidence,
            sentiment_provider=rec.sentiment_provider,
            sentiment_analyzed_at=rec.sentiment_analyzed_at,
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
            assignment_history=[
                ComplaintAssignmentResponse.from_record(a) for a in detail.assignment_history
            ],
        )


class StaffAssignmentMutationResponse(BaseModel):
    """Staff-facing assignment/unassignment/reclassify mutation response."""

    complaint_id: str
    originating_channel: Channel
    language: Language
    category_code: str
    category_label: str
    location: str
    urgency: UrgencyLevel
    status: ComplaintStatus
    assigned_department_code: str | None = None
    assigned_officer_id: str | None = None
    routing_status: RoutingStatus
    routing_failure_reason: str | None = None
    version: int
    resolution_summary: str | None = None
    dispute_count: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_record(cls, rec: ComplaintRecord) -> StaffAssignmentMutationResponse:
        return cls(
            complaint_id=rec.complaint_id,
            originating_channel=rec.originating_channel,
            language=rec.language,
            category_code=rec.category_code,
            category_label=rec.category_label,
            location=rec.location,
            urgency=rec.urgency,
            status=rec.status,
            assigned_department_code=rec.assigned_department_code,
            assigned_officer_id=rec.assigned_officer_id,
            routing_status=rec.routing_status,
            routing_failure_reason=rec.routing_failure_reason,
            version=rec.version,
            resolution_summary=rec.resolution_summary,
            dispute_count=rec.dispute_count,
            created_at=rec.created_at,
            updated_at=rec.updated_at,
        )


class AssignComplaintRequest(BaseModel):
    """Officer/supervisor request assigning department and/or officer."""

    model_config = ConfigDict(extra="forbid")

    department_code: str = Field(min_length=2, max_length=64)
    officer_id: str | None = Field(default=None, max_length=128)
    reason: str = Field(default="Assigned by authorized officer.", min_length=3, max_length=500)
    internal_remark: str | None = Field(default=None, max_length=2000)
    expected_version: int | None = Field(default=None, ge=1)


class UnassignOfficerRequest(BaseModel):
    """Supervisor/admin request clearing the assigned officer while preserving department."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=1000)
    internal_remark: str | None = Field(default=None, max_length=2000)
    expected_version: int | None = Field(default=None, ge=1)


class ReclassifyComplaintRequest(BaseModel):
    """Supervisor/admin request reclassifying complaint category and recalculating routing."""

    model_config = ConfigDict(extra="forbid")

    category_code: str = Field(min_length=2, max_length=64)
    subcategory_code: str | None = Field(default=None, max_length=64)
    reason: str = Field(min_length=3, max_length=1000)
    internal_remark: str | None = Field(default=None, max_length=2000)
    expected_version: int | None = Field(default=None, ge=1)


class DepartmentOfficerResponse(BaseModel):
    """Department officer directory entry exposed cleanly to authorized staff."""

    officer_id: str
    display_name: str
    department_code: str
    jurisdiction: str | None = None
    taluka: str | None = None
    category_specializations: list[str]
    is_supervisor: bool
    is_active: bool
    is_available: bool
    max_active_workload: int
    source_version: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_record(cls, rec: DepartmentOfficerRecord) -> DepartmentOfficerResponse:
        return cls(
            officer_id=rec.officer_id,
            display_name=rec.display_name,
            department_code=rec.department_code,
            jurisdiction=rec.jurisdiction,
            taluka=rec.taluka,
            category_specializations=list(rec.category_specializations),
            is_supervisor=rec.is_supervisor,
            is_active=rec.is_active,
            is_available=rec.is_available,
            max_active_workload=rec.max_active_workload,
            source_version=rec.source_version,
            created_at=rec.created_at,
            updated_at=rec.updated_at,
        )


class OfficerListResponse(BaseModel):
    """List wrapper for department officer directory."""

    items: list[DepartmentOfficerResponse]
    total: int


class DepartmentOfficerUpsertRequest(BaseModel):
    """Admin request creating or updating a department officer entry."""

    model_config = ConfigDict(extra="forbid")

    officer_id: str = Field(min_length=2, max_length=128)
    display_name: str = Field(min_length=1, max_length=160)
    department_code: str = Field(min_length=2, max_length=64)
    jurisdiction: str | None = Field(default=None, max_length=128)
    taluka: str | None = Field(default=None, max_length=128)
    category_specializations: list[str] = Field(default_factory=list)
    is_supervisor: bool = False
    is_active: bool = True
    is_available: bool = True
    max_active_workload: int = Field(default=10, ge=1, le=500)
    source_version: str = Field(default="synthetic-demo-v1", min_length=1, max_length=64)


class OfficerCsvImportRequest(BaseModel):
    """Admin CSV payload importing or updating department officers idempotently."""

    model_config = ConfigDict(extra="forbid")

    csv_text: str = Field(min_length=10, max_length=500_000)


class OfficerImportSummaryResponse(BaseModel):
    """Idempotent officer CSV import result."""

    officers_upserted: int
    source_version: str
    officer_ids: list[str]


class OfficerWorkloadResponse(BaseModel):
    """Real-time officer workload and capacity metrics."""

    officer: DepartmentOfficerResponse
    active_complaint_count: int
    pending_complaint_count: int
    overdue_complaint_count: int
    urgent_complaint_count: int
    utilization_ratio: float
    is_at_capacity: bool

    @classmethod
    def from_summary(cls, summary: OfficerWorkloadSummary) -> OfficerWorkloadResponse:
        return cls(
            officer=DepartmentOfficerResponse.from_record(summary.officer),
            active_complaint_count=summary.active_complaint_count,
            pending_complaint_count=summary.pending_complaint_count,
            overdue_complaint_count=summary.overdue_complaint_count,
            urgent_complaint_count=summary.urgent_complaint_count,
            utilization_ratio=summary.utilization_ratio,
            is_at_capacity=summary.is_at_capacity,
        )


class DepartmentWorkloadResponse(BaseModel):
    """Real-time department-wide queue, officer count, capacity, and imbalance telemetry."""

    department_code: str
    department_name: str
    is_active: bool
    total_active_complaints: int
    awaiting_officer_count: int
    overdue_count: int
    urgent_count: int
    active_officers_count: int
    available_officers_count: int
    total_capacity: int
    available_capacity: int
    workload_imbalance_detected: bool

    @classmethod
    def from_summary(cls, summary: DepartmentWorkloadSummary) -> DepartmentWorkloadResponse:
        return cls(
            department_code=summary.department_code,
            department_name=summary.department_name,
            is_active=summary.is_active,
            total_active_complaints=summary.total_active_complaints,
            awaiting_officer_count=summary.awaiting_officer_count,
            overdue_count=summary.overdue_count,
            urgent_count=summary.urgent_count,
            active_officers_count=summary.active_officers_count,
            available_officers_count=summary.available_officers_count,
            total_capacity=summary.total_capacity,
            available_capacity=summary.available_capacity,
            workload_imbalance_detected=summary.workload_imbalance_detected,
        )


class WorkloadsDashboardResponse(BaseModel):
    """Unified officer and department workload telemetry response."""

    officers: list[OfficerWorkloadResponse]
    departments: list[DepartmentWorkloadResponse]


class ComplaintAssignmentResponse(BaseModel):
    """Immutable assignment audit history DTO."""

    assignment_id: UUID
    complaint_id: str
    previous_department_code: str | None = None
    new_department_code: str | None = None
    previous_officer_id: str | None = None
    new_officer_id: str | None = None
    assignment_source: AssignmentSource
    routing_status: RoutingStatus
    reason: str
    internal_remark: str | None = None
    actor_type: ActorType
    actor_id: str
    policy_decision_id: UUID | None = None
    metadata: dict[str, Any]
    created_at: datetime

    @classmethod
    def from_record(cls, rec: ComplaintAssignmentRecord) -> ComplaintAssignmentResponse:
        return cls(
            assignment_id=rec.assignment_id,
            complaint_id=rec.complaint_id,
            previous_department_code=rec.previous_department_code,
            new_department_code=rec.new_department_code,
            previous_officer_id=rec.previous_officer_id,
            new_officer_id=rec.new_officer_id,
            assignment_source=rec.assignment_source,
            routing_status=rec.routing_status,
            reason=rec.reason,
            internal_remark=rec.internal_remark,
            actor_type=rec.actor_type,
            actor_id=rec.actor_id,
            policy_decision_id=rec.policy_decision_id,
            metadata=dict(rec.metadata),
            created_at=rec.created_at,
        )


class ComplaintAssignmentHistoryResponse(BaseModel):
    """Ordered assignment and routing audit trail for one grievance."""

    complaint_id: str
    items: list[ComplaintAssignmentResponse]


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
