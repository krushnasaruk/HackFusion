"""Shared test fixtures and stub adapters for HackFusion Phase 1."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.ai.providers.base import AIModelProvider
from app.ai.providers.factory import build_ai_provider
from app.ai.sentiment import SentimentAnalyzer
from app.ai.services.ai_triage_service import AITriageService
from app.ai.stt import build_stt_provider
from app.api.container import ServiceContainer
from app.channels.intake_service import UnifiedChannelIntakeService
from app.channels.telegram.adapter import TelegramBotAdapter
from app.channels.telegram.conversation import InMemoryConversationStore
from app.channels.telegram.handlers import TelegramUpdateHandler
from app.channels.whatsapp.adapter import WhatsAppCloudAdapter
from app.channels.whatsapp.client import MockWhatsAppTransport
from app.channels.whatsapp.handlers import WhatsAppUpdateHandler
from app.core.config import Settings
from app.core.security import ActorContext
from app.database.engine import NoOpTransactionManager
from app.embeddings.providers.base import EmbeddingProvider
from app.embeddings.providers.factory import build_embedding_provider
from app.embeddings.services.embedding_service import EmbeddingService
from app.historical.services.duplicate_detection_service import DuplicateDetectionService
from app.historical.services.import_service import HistoricalImportService
from app.historical.services.incident_service import IncidentService
from app.historical.services.retrieval_service import HistoricalRetrievalService
from app.infrastructure.assignment_repository import InMemoryAssignmentRepository
from app.infrastructure.audit import InMemoryAuditSink
from app.infrastructure.auth import FailClosedAuthVerifier, build_auth_verifier
from app.infrastructure.complaint_repository import (
    InMemoryCategoryRepository,
    InMemoryComplaintRepository,
)
from app.infrastructure.historical_repository import InMemoryHistoricalRepository
from app.infrastructure.master_data_repository import InMemoryMasterDataRepository
from app.infrastructure.observability import LangfuseCompatibleTracer, NoOpObservabilityTracer
from app.infrastructure.phase8_repository import (
    InMemoryCitizenChallengeRepository,
    InMemoryCommunicationRepository,
    InMemoryNotificationRepository,
    InMemoryWebhookEventRepository,
    InMemoryWorkerHeartbeatRepository,
)
from app.infrastructure.policy_repository import InMemoryPolicyRepository
from app.infrastructure.prediction_repository import InMemoryPredictionRepository
from app.infrastructure.telemetry_repository import InMemoryTelemetryRepository
from app.interfaces.auth import AuthVerifier
from app.interfaces.database import DatabaseHealthResult, DatabaseProbe
from app.main import create_app
from app.models.enums import HealthStatus, NotificationChannel
from app.notifications.channels import (
    EmailNotificationSender,
    ExternalNotificationSender,
    InAppNotificationSender,
    SMSNotificationSender,
    TelegramDispatchCallable,
    TelegramNotificationSender,
    WhatsAppNotificationSender,
)
from app.notifications.service import UnifiedNotificationService
from app.notifications.webhook_dispatcher import (
    DepartmentWebhookDispatcher,
    InMemoryDepartmentWebhookDeliveryRepository,
)
from app.ops.tracker import OperationalMetricsTracker
from app.prediction.services.prioritization_service import PrioritizationService
from app.prediction.services.recurrence_prediction_service import RecurrencePredictionService
from app.prediction.services.sla_prediction_service import SLAPredictionService
from app.realtime.broker import RealtimeEventBroker
from app.services.assignment_service import AssignmentEngineService
from app.services.complaint_service import ComplaintService
from app.services.complaint_workflow_service import ComplaintWorkflowService
from app.services.master_data_service import MasterDataService
from app.services.observability_service import ObservabilityService
from app.services.policy_service import PolicyService


class FixedClock:
    """Deterministic Clock returning a fixed UTC timestamp."""

    def __init__(self, fixed_time: datetime | None = None) -> None:
        self._fixed_time = fixed_time or datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)

    def now_utc(self) -> datetime:
        return self._fixed_time

    def advance(self, *, seconds: int = 0) -> None:
        """Advance fixed test clock deterministically by seconds."""
        self._fixed_time = self._fixed_time + timedelta(seconds=seconds)


class StubDatabaseProbe:
    """Configurable DatabaseProbe stub for testing readiness outcomes."""

    def __init__(
        self,
        *,
        status: HealthStatus = HealthStatus.OK,
        backend: str = "stub",
        detail: str = "Stub database healthy.",
    ) -> None:
        self._result = DatabaseHealthResult(status=status, backend=backend, detail=detail)

    async def check_health(self) -> DatabaseHealthResult:
        return self._result


class StubAuthVerifier:
    """Token-mapping AuthVerifier used exclusively inside tests."""

    def __init__(self, token_map: dict[str, ActorContext]) -> None:
        self._token_map = token_map

    async def authenticate(self, authorization_header: str | None) -> ActorContext | None:
        if not authorization_header or not authorization_header.startswith("Bearer "):
            return None
        token = authorization_header.removeprefix("Bearer ").strip()
        return self._token_map.get(token)


@pytest.fixture
def fixed_clock() -> FixedClock:
    """Return a deterministic UTC clock fixture."""
    return FixedClock()


@pytest.fixture
def test_settings() -> Settings:
    """Return isolated test Settings without reading external .env files."""
    return Settings.for_testing(cors_allowed_origins=["http://localhost:3000"])


def make_test_container(
    settings: Settings,
    *,
    clock: FixedClock | None = None,
    database_probe: DatabaseProbe | None = None,
    auth_verifier: AuthVerifier | None = None,
    ai_provider: AIModelProvider | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    telegram_dispatcher: TelegramDispatchCallable | None = None,
) -> ServiceContainer:
    """Build a ServiceContainer with explicit test doubles."""
    resolved_clock = clock or FixedClock()
    observability_tracer = (
        LangfuseCompatibleTracer(
            enabled=settings.observability_enabled,
            langfuse_enabled=settings.langfuse_enabled,
            langfuse_host=settings.langfuse_host,
            public_key=(
                settings.langfuse_public_key.get_secret_value()
                if settings.langfuse_public_key is not None
                else None
            ),
            secret_key=(
                settings.langfuse_secret_key.get_secret_value()
                if settings.langfuse_secret_key is not None
                else None
            ),
        )
        if (settings.observability_enabled or settings.langfuse_enabled)
        else NoOpObservabilityTracer()
    )
    ops_tracker = OperationalMetricsTracker()
    resolved_ai_provider = ai_provider or build_ai_provider(settings)
    stt_provider = build_stt_provider(settings)
    sentiment_analyzer = SentimentAnalyzer(settings=settings, clock=resolved_clock)
    resolved_embedding_provider = embedding_provider or build_embedding_provider(settings)
    audit_sink = InMemoryAuditSink()
    category_repository = InMemoryCategoryRepository()
    complaint_repository = InMemoryComplaintRepository()
    communication_repository = InMemoryCommunicationRepository()
    webhook_event_repository = InMemoryWebhookEventRepository()
    notification_repository = InMemoryNotificationRepository()
    citizen_challenge_repository = InMemoryCitizenChallengeRepository()
    worker_heartbeat_repository = InMemoryWorkerHeartbeatRepository()
    master_data_repository = InMemoryMasterDataRepository()
    assignment_repository = InMemoryAssignmentRepository(
        complaint_repo=complaint_repository,
        master_data_repo=master_data_repository,
    )
    policy_repository = InMemoryPolicyRepository(
        default_version=settings.policy_version,
        confidence_threshold=settings.policy_confidence_threshold,
        default_human_review=settings.policy_default_human_review,
    )
    historical_repository = InMemoryHistoricalRepository(
        complaint_repository=complaint_repository,
        schema_dimensions=settings.embedding_dimensions,
    )
    prediction_repository = InMemoryPredictionRepository(
        complaint_repository=complaint_repository,
        historical_repository=historical_repository,
        policy_repository=policy_repository,
    )
    transaction_manager = NoOpTransactionManager()
    realtime_broker = RealtimeEventBroker(clock=resolved_clock)
    telemetry_repository = InMemoryTelemetryRepository()
    observability_service = ObservabilityService(
        telemetry_repo=telemetry_repository,
        settings=settings,
        clock=resolved_clock,
    )
    whatsapp_transport = MockWhatsAppTransport()
    senders: dict[NotificationChannel, ExternalNotificationSender] = {
        NotificationChannel.IN_APP: InAppNotificationSender(),
        NotificationChannel.TELEGRAM: TelegramNotificationSender(dispatcher=telegram_dispatcher),
        NotificationChannel.WHATSAPP: WhatsAppNotificationSender(whatsapp_transport),
        NotificationChannel.EMAIL: EmailNotificationSender(),
        NotificationChannel.SMS: SMSNotificationSender(),
    }
    notification_service = UnifiedNotificationService(
        repository=notification_repository,
        audit_sink=audit_sink,
        clock=resolved_clock,
        settings=settings,
        senders=senders,
        policy_repository=policy_repository,
        master_data_repository=master_data_repository,
        realtime_broker=realtime_broker,
        on_failure_callback=ops_tracker.record_notification_failure,
    )
    embedding_service = EmbeddingService(
        provider=resolved_embedding_provider,
        audit_sink=audit_sink,
        clock=resolved_clock,
        settings=settings,
        tracer=observability_tracer,
        schema_dimensions=settings.embedding_dimensions,
    )
    master_data_service = MasterDataService(
        master_repo=master_data_repository,
        legacy_category_repo=category_repository,
        audit_sink=audit_sink,
        clock=resolved_clock,
        settings=settings,
        transaction_manager=transaction_manager,
    )
    policy_service = PolicyService(
        master_repo=master_data_repository,
        policy_repo=policy_repository,
        audit_sink=audit_sink,
        clock=resolved_clock,
        settings=settings,
        transaction_manager=transaction_manager,
    )
    historical_import_service = HistoricalImportService(
        historical_repo=historical_repository,
        embedding_service=embedding_service,
        audit_sink=audit_sink,
        clock=resolved_clock,
        settings=settings,
        master_repo=master_data_repository,
        legacy_category_repo=category_repository,
        transaction_manager=transaction_manager,
        schema_dimensions=settings.embedding_dimensions,
    )
    historical_retrieval_service = HistoricalRetrievalService(
        historical_repo=historical_repository,
        embedding_service=embedding_service,
        audit_sink=audit_sink,
        clock=resolved_clock,
        settings=settings,
        complaint_repo=complaint_repository,
        tracer=observability_tracer,
    )
    duplicate_detection_service = DuplicateDetectionService(
        complaint_repo=complaint_repository,
        historical_repo=historical_repository,
        embedding_service=embedding_service,
        audit_sink=audit_sink,
        clock=resolved_clock,
        settings=settings,
        tracer=observability_tracer,
    )
    incident_service = IncidentService(
        historical_repo=historical_repository,
        complaint_repo=complaint_repository,
        audit_sink=audit_sink,
        clock=resolved_clock,
        transaction_manager=transaction_manager,
    )
    sla_prediction_service = SLAPredictionService(
        prediction_repo=prediction_repository,
        complaint_repo=complaint_repository,
        audit_sink=audit_sink,
        clock=resolved_clock,
        settings=settings,
        master_repo=master_data_repository,
        transaction_manager=transaction_manager,
        tracer=observability_tracer,
    )
    recurrence_prediction_service = RecurrencePredictionService(
        prediction_repo=prediction_repository,
        historical_repo=historical_repository,
        clock=resolved_clock,
        settings=settings,
        master_repo=master_data_repository,
    )
    prioritization_service = PrioritizationService(
        prediction_repo=prediction_repository,
        historical_repo=historical_repository,
        sla_service=sla_prediction_service,
        recurrence_service=recurrence_prediction_service,
        audit_sink=audit_sink,
        clock=resolved_clock,
        settings=settings,
        transaction_manager=transaction_manager,
    )
    ai_triage_service = AITriageService(
        provider=resolved_ai_provider,
        master_repo=master_data_repository,
        legacy_category_repo=category_repository,
        policy_service=policy_service,
        audit_sink=audit_sink,
        clock=resolved_clock,
        settings=settings,
        tracer=observability_tracer,
        historical_retrieval_service=historical_retrieval_service,
    )
    department_webhook_delivery_repository = InMemoryDepartmentWebhookDeliveryRepository()
    department_webhook_dispatcher = DepartmentWebhookDispatcher(
        delivery_repo=department_webhook_delivery_repository,
        master_repo=master_data_repository,
        clock=resolved_clock,
        settings=settings,
        observability_service=observability_service,
    )
    assignment_service = AssignmentEngineService(
        complaint_repository=complaint_repository,
        assignment_repository=assignment_repository,
        master_data_repository=master_data_repository,
        audit_sink=audit_sink,
        clock=resolved_clock,
        transaction_manager=transaction_manager,
        policy_repository=policy_repository,
        policy_service=policy_service,
        prediction_repository=prediction_repository,
        notification_service=notification_service,
        realtime_broker=realtime_broker,
        department_webhook_dispatcher=department_webhook_dispatcher,
    )
    complaint_service = ComplaintService(
        repository=complaint_repository,
        audit_sink=audit_sink,
        clock=resolved_clock,
        settings=settings,
        category_repository=category_repository,
        transaction_manager=transaction_manager,
        master_data_repository=master_data_repository,
        policy_service=policy_service,
        notification_service=notification_service,
        realtime_broker=realtime_broker,
        observability_service=observability_service,
        department_webhook_dispatcher=department_webhook_dispatcher,
        sentiment_analyzer=sentiment_analyzer,
        assignment_service=assignment_service,
    )
    complaint_workflow_service = ComplaintWorkflowService(
        complaint_repository=complaint_repository,
        communication_repository=communication_repository,
        audit_sink=audit_sink,
        clock=resolved_clock,
        policy_repository=policy_repository,
        master_data_repository=master_data_repository,
        historical_repository=historical_repository,
        incident_service=incident_service,
        duplicate_service=duplicate_detection_service,
        retrieval_service=historical_retrieval_service,
        sla_service=sla_prediction_service,
        prioritization_service=prioritization_service,
        notification_service=notification_service,
        realtime_broker=realtime_broker,
        transaction_manager=transaction_manager,
        department_webhook_dispatcher=department_webhook_dispatcher,
        assignment_service=assignment_service,
    )
    intake_service = UnifiedChannelIntakeService(
        complaint_service=complaint_service,
        clock=resolved_clock,
        settings=settings,
        ai_triage_service=ai_triage_service,
    )
    conversation_store = InMemoryConversationStore()
    whatsapp_conversation_store = InMemoryConversationStore()
    telegram_handler = TelegramUpdateHandler(
        complaint_service=complaint_service,
        conversation_store=conversation_store,
        clock=resolved_clock,
        settings=settings,
        ai_triage_service=ai_triage_service,
        intake_service=intake_service,
    )
    telegram_adapter = TelegramBotAdapter(
        handler=telegram_handler,
        bot_token=settings.telegram_bot_token,
        stt_provider=stt_provider,
        settings=settings,
    )
    whatsapp_handler = WhatsAppUpdateHandler(
        intake_service=intake_service,
        conversation_store=whatsapp_conversation_store,
        webhook_repo=webhook_event_repository,
        notification_repo=notification_repository,
        clock=resolved_clock,
        settings=settings,
    )
    whatsapp_adapter = WhatsAppCloudAdapter(
        handler=whatsapp_handler,
        transport=whatsapp_transport,
    )
    resolved_verifier = (
        auth_verifier
        if auth_verifier is not None
        else (
            build_auth_verifier(settings, clock=resolved_clock)
            if settings.auth_signing_secret is not None
            else FailClosedAuthVerifier()
        )
    )
    return ServiceContainer(
        settings=settings,
        clock=resolved_clock,
        database_manager=None,
        transaction_manager=transaction_manager,
        database_probe=database_probe or StubDatabaseProbe(),
        audit_sink=audit_sink,
        observability_tracer=observability_tracer,
        ops_tracker=ops_tracker,
        telemetry_repository=telemetry_repository,
        observability_service=observability_service,
        auth_verifier=resolved_verifier,
        category_repository=category_repository,
        complaint_repository=complaint_repository,
        assignment_repository=assignment_repository,
        communication_repository=communication_repository,
        webhook_event_repository=webhook_event_repository,
        notification_repository=notification_repository,
        citizen_challenge_repository=citizen_challenge_repository,
        worker_heartbeat_repository=worker_heartbeat_repository,
        master_data_repository=master_data_repository,
        policy_repository=policy_repository,
        historical_repository=historical_repository,
        prediction_repository=prediction_repository,
        ai_provider=resolved_ai_provider,
        stt_provider=stt_provider,
        embedding_provider=resolved_embedding_provider,
        embedding_service=embedding_service,
        master_data_service=master_data_service,
        policy_service=policy_service,
        assignment_service=assignment_service,
        historical_import_service=historical_import_service,
        historical_retrieval_service=historical_retrieval_service,
        duplicate_detection_service=duplicate_detection_service,
        incident_service=incident_service,
        sla_prediction_service=sla_prediction_service,
        recurrence_prediction_service=recurrence_prediction_service,
        prioritization_service=prioritization_service,
        ai_triage_service=ai_triage_service,
        realtime_broker=realtime_broker,
        notification_service=notification_service,
        department_webhook_delivery_repository=department_webhook_delivery_repository,
        department_webhook_dispatcher=department_webhook_dispatcher,
        complaint_service=complaint_service,
        complaint_workflow_service=complaint_workflow_service,
        intake_service=intake_service,
        conversation_store=conversation_store,
        whatsapp_conversation_store=whatsapp_conversation_store,
        telegram_handler=telegram_handler,
        telegram_adapter=telegram_adapter,
        whatsapp_transport=whatsapp_transport,
        whatsapp_handler=whatsapp_handler,
        whatsapp_adapter=whatsapp_adapter,
    )


@pytest.fixture
def test_app(test_settings: Settings, fixed_clock: FixedClock) -> FastAPI:
    """Create a FastAPI app wired with deterministic test defaults."""
    container = make_test_container(test_settings, clock=fixed_clock)
    return create_app(settings=test_settings, container=container)


@pytest.fixture
def client(test_app: FastAPI) -> Iterator[TestClient]:
    """Yield a TestClient with lifespan events active."""
    with TestClient(test_app, raise_server_exceptions=False) as test_client:
        yield test_client
