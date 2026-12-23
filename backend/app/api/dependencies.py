"""FastAPI dependency providers backed by ServiceContainer."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Header, Request

from app.ai.providers.base import AIModelProvider
from app.ai.services.ai_triage_service import AITriageService
from app.ai.stt import SpeechToTextProvider
from app.api.container import ServiceContainer
from app.channels.telegram.adapter import TelegramBotAdapter
from app.channels.telegram.conversation import ConversationStore
from app.channels.telegram.handlers import TelegramUpdateHandler
from app.core.config import Settings
from app.core.errors import AuthenticationError, ServiceUnavailableError
from app.core.security import ActorContext, ensure_actor_authorized
from app.embeddings.providers.base import EmbeddingProvider
from app.embeddings.services.embedding_service import EmbeddingService
from app.historical.services.duplicate_detection_service import DuplicateDetectionService
from app.historical.services.import_service import HistoricalImportService
from app.historical.services.incident_service import IncidentService
from app.historical.services.retrieval_service import HistoricalRetrievalService
from app.interfaces.assignment import AssignmentRepository
from app.interfaces.audit import AuditSink
from app.interfaces.auth import AuthVerifier
from app.interfaces.clock import Clock
from app.interfaces.complaint import CategoryRepository, ComplaintRepository
from app.interfaces.database import DatabaseProbe
from app.interfaces.historical import HistoricalRepository
from app.interfaces.master_data import MasterDataRepository
from app.interfaces.observability import ObservabilityTracer
from app.interfaces.phase8 import (
    CitizenChallengeRepository,
    CommunicationRepository,
    NotificationRepository,
    WebhookEventRepository,
    WorkerHeartbeatRepository,
)
from app.interfaces.policy import PolicyRepository
from app.interfaces.prediction import PredictionRepository
from app.models.enums import Role
from app.notifications.service import UnifiedNotificationService
from app.ops.tracker import OperationalMetricsTracker
from app.prediction.services.prioritization_service import PrioritizationService
from app.prediction.services.recurrence_prediction_service import RecurrencePredictionService
from app.prediction.services.sla_prediction_service import SLAPredictionService
from app.realtime.broker import RealtimeEventBroker
from app.services.assignment_service import AssignmentEngineService
from app.services.complaint_service import ComplaintService
from app.services.complaint_workflow_service import ComplaintWorkflowService
from app.services.health_service import HealthService
from app.services.master_data_service import MasterDataService
from app.services.policy_service import PolicyService


def get_container(request: Request) -> ServiceContainer:
    """Retrieve the active ServiceContainer from FastAPI app state."""
    container = getattr(request.app.state, "container", None)
    if not isinstance(container, ServiceContainer):
        raise ServiceUnavailableError(
            "Application service container is not initialized.",
            code="container_not_initialized",
        )
    return container


def get_app_settings(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> Settings:
    """Provide active application Settings."""
    return container.settings


def get_clock(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> Clock:
    """Provide active UTC Clock."""
    return container.clock


def get_database_probe(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> DatabaseProbe:
    """Provide active DatabaseProbe."""
    return container.database_probe


def get_audit_sink(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> AuditSink:
    """Provide active AuditSink."""
    return container.audit_sink


def get_observability_tracer(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> ObservabilityTracer:
    """Provide active ObservabilityTracer."""
    return container.observability_tracer


def get_auth_verifier(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> AuthVerifier:
    """Provide active AuthVerifier."""
    return container.auth_verifier


def get_category_repository(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> CategoryRepository:
    """Provide active CategoryRepository."""
    return container.category_repository


def get_complaint_repository(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> ComplaintRepository:
    """Provide active ComplaintRepository."""
    return container.complaint_repository


def get_complaint_service(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> ComplaintService:
    """Provide active ComplaintService."""
    return container.complaint_service


def get_master_data_repository(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> MasterDataRepository:
    """Provide active MasterDataRepository."""
    return container.master_data_repository


def get_policy_repository(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> PolicyRepository:
    """Provide active PolicyRepository."""
    return container.policy_repository


def get_master_data_service(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> MasterDataService:
    """Provide active MasterDataService."""
    return container.master_data_service


def get_stt_provider(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> SpeechToTextProvider:
    """Provide active SpeechToTextProvider."""
    return container.stt_provider


def get_policy_service(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> PolicyService:
    """Provide active PolicyService."""
    return container.policy_service


def get_ai_provider(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> AIModelProvider:
    """Provide active AIModelProvider."""
    return container.ai_provider


def get_ai_triage_service(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> AITriageService:
    """Provide active AITriageService."""
    return container.ai_triage_service


def get_historical_repository(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> HistoricalRepository:
    """Provide active HistoricalRepository."""
    return container.historical_repository


def get_embedding_provider(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> EmbeddingProvider:
    """Provide active EmbeddingProvider."""
    return container.embedding_provider


def get_embedding_service(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> EmbeddingService:
    """Provide active EmbeddingService."""
    return container.embedding_service


def get_historical_import_service(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> HistoricalImportService:
    """Provide active HistoricalImportService."""
    return container.historical_import_service


def get_historical_retrieval_service(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> HistoricalRetrievalService:
    """Provide active HistoricalRetrievalService."""
    return container.historical_retrieval_service


def get_duplicate_detection_service(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> DuplicateDetectionService:
    """Provide active DuplicateDetectionService."""
    return container.duplicate_detection_service


def get_incident_service(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> IncidentService:
    """Provide active IncidentService."""
    return container.incident_service


def get_prediction_repository(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> PredictionRepository:
    """Provide active PredictionRepository."""
    return container.prediction_repository


def get_sla_prediction_service(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> SLAPredictionService:
    """Provide active SLAPredictionService."""
    return container.sla_prediction_service


def get_recurrence_prediction_service(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> RecurrencePredictionService:
    """Provide active RecurrencePredictionService."""
    return container.recurrence_prediction_service


def get_prioritization_service(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> PrioritizationService:
    """Provide active PrioritizationService."""
    return container.prioritization_service


def get_conversation_store(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> ConversationStore:
    """Provide active Telegram ConversationStore."""
    return container.conversation_store


def get_telegram_handler(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> TelegramUpdateHandler:
    """Provide active TelegramUpdateHandler."""
    return container.telegram_handler


def get_telegram_adapter(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> TelegramBotAdapter:
    """Provide active TelegramBotAdapter."""
    return container.telegram_adapter


def get_complaint_workflow_service(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> ComplaintWorkflowService:
    """Provide active ComplaintWorkflowService."""
    return container.complaint_workflow_service


def get_assignment_repository(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> AssignmentRepository:
    """Provide active AssignmentRepository."""
    return container.assignment_repository


def get_assignment_service(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> AssignmentEngineService:
    """Provide active AssignmentEngineService."""
    return container.assignment_service


def get_notification_service(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> UnifiedNotificationService:
    """Provide active UnifiedNotificationService."""
    return container.notification_service


def get_communication_repository(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> CommunicationRepository:
    """Provide active CommunicationRepository."""
    return container.communication_repository


def get_webhook_event_repository(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> WebhookEventRepository:
    """Provide active WebhookEventRepository."""
    return container.webhook_event_repository


def get_notification_repository(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> NotificationRepository:
    """Provide active NotificationRepository."""
    return container.notification_repository


def get_citizen_challenge_repository(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> CitizenChallengeRepository:
    """Provide active CitizenChallengeRepository."""
    return container.citizen_challenge_repository


def get_worker_heartbeat_repository(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> WorkerHeartbeatRepository:
    """Provide active WorkerHeartbeatRepository."""
    return container.worker_heartbeat_repository


def get_realtime_broker(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> RealtimeEventBroker:
    """Provide active RealtimeEventBroker."""
    return container.realtime_broker


def get_ops_tracker(
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> OperationalMetricsTracker:
    """Provide active OperationalMetricsTracker."""
    return container.ops_tracker


def get_health_service(
    settings: Annotated[Settings, Depends(get_app_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    database_probe: Annotated[DatabaseProbe, Depends(get_database_probe)],
) -> HealthService:
    """Provide HealthService wired with injected dependencies."""
    return HealthService(
        settings=settings,
        clock=clock,
        database_probe=database_probe,
    )


async def get_optional_actor(
    verifier: Annotated[AuthVerifier, Depends(get_auth_verifier)],
    authorization: Annotated[str | None, Header()] = None,
) -> ActorContext | None:
    """Attempt to authenticate the incoming request without failing on absence."""
    return await verifier.authenticate(authorization)


def get_current_actor(
    actor: Annotated[ActorContext | None, Depends(get_optional_actor)],
) -> ActorContext:
    """Require an authenticated caller, failing closed otherwise."""
    if actor is None:
        raise AuthenticationError()
    return actor


def require_roles(*allowed_roles: Role) -> Callable[..., ActorContext]:
    """Build a FastAPI dependency enforcing role-based access control."""
    allowed_set = frozenset(allowed_roles)

    def _enforce_role(
        actor: Annotated[ActorContext | None, Depends(get_optional_actor)],
    ) -> ActorContext:
        return ensure_actor_authorized(actor, allowed_set)

    return _enforce_role
