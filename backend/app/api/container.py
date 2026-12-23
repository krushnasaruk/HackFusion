"""Explicit dependency-injection container for backend services and adapters."""

from __future__ import annotations

from dataclasses import dataclass

from app.ai.providers.base import AIModelProvider
from app.ai.providers.factory import build_ai_provider
from app.ai.sentiment import SentimentAnalyzer
from app.ai.services.ai_triage_service import AITriageService
from app.ai.stt import SpeechToTextProvider, build_stt_provider
from app.channels.intake_service import UnifiedChannelIntakeService
from app.channels.telegram.adapter import PTBBotReplySender, TelegramBotAdapter
from app.channels.telegram.conversation import ConversationStore, InMemoryConversationStore
from app.channels.telegram.handlers import TelegramUpdateHandler
from app.channels.whatsapp.adapter import WhatsAppCloudAdapter
from app.channels.whatsapp.client import (
    HttpxWhatsAppTransport,
    MockWhatsAppTransport,
    WhatsAppCloudTransport,
)
from app.channels.whatsapp.handlers import WhatsAppUpdateHandler
from app.core.config import Settings
from app.database.engine import (
    DatabaseManager,
    InMemoryDatabaseProbe,
    NoOpTransactionManager,
    PostgreSQLDatabaseProbe,
    TransactionManager,
)
from app.database.tables import PGVECTOR_EMBEDDING_DIMENSIONS
from app.embeddings.providers.base import EmbeddingProvider
from app.embeddings.providers.factory import build_embedding_provider
from app.embeddings.services.embedding_service import EmbeddingService
from app.historical.services.duplicate_detection_service import DuplicateDetectionService
from app.historical.services.import_service import HistoricalImportService
from app.historical.services.incident_service import IncidentService
from app.historical.services.retrieval_service import HistoricalRetrievalService
from app.infrastructure.assignment_repository import (
    InMemoryAssignmentRepository,
    PostgreSQLAssignmentRepository,
)
from app.infrastructure.audit import InMemoryAuditSink
from app.infrastructure.auth import build_auth_verifier
from app.infrastructure.clock import SystemClock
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
from app.infrastructure.postgres_historical_repository import PostgreSQLHistoricalRepository
from app.infrastructure.postgres_master_data_repository import PostgreSQLMasterDataRepository
from app.infrastructure.postgres_phase8_repository import (
    PostgreSQLCitizenChallengeRepository,
    PostgreSQLCommunicationRepository,
    PostgreSQLNotificationRepository,
    PostgreSQLWebhookEventRepository,
    PostgreSQLWorkerHeartbeatRepository,
)
from app.infrastructure.postgres_policy_repository import PostgreSQLPolicyRepository
from app.infrastructure.postgres_prediction_repository import PostgreSQLPredictionRepository
from app.infrastructure.postgres_repositories import (
    PostgreSQLAuditSink,
    PostgreSQLCategoryRepository,
    PostgreSQLComplaintRepository,
    PostgreSQLConversationStore,
)
from app.infrastructure.prediction_repository import InMemoryPredictionRepository
from app.infrastructure.telemetry_repository import (
    InMemoryTelemetryRepository,
    PostgreSQLTelemetryRepository,
)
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
from app.interfaces.telemetry import TelemetryRepository
from app.models.enums import Channel, Environment, NotificationChannel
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
    DepartmentWebhookDeliveryRepository,
    DepartmentWebhookDispatcher,
    InMemoryDepartmentWebhookDeliveryRepository,
    PostgreSQLDepartmentWebhookDeliveryRepository,
)
from app.ops.tracker import OperationalMetricsTracker
from app.prediction.services.prioritization_service import PrioritizationService
from app.prediction.services.recurrence_prediction_service import RecurrencePredictionService
from app.prediction.services.sla_prediction_service import SLAPredictionService
from app.realtime.broker import RealtimeEventBroker
from app.services.assignment_service import AssignmentEngineService
from app.services.complaint_service import ComplaintService, resolve_category_catalogue
from app.services.complaint_workflow_service import ComplaintWorkflowService
from app.services.master_data_service import MasterDataService
from app.services.observability_service import ObservabilityService
from app.services.policy_service import PolicyService


@dataclass(frozen=True, slots=True)
class ServiceContainer:
    """Immutable dependency bundle attached to FastAPI application state."""

    settings: Settings
    clock: Clock
    database_manager: DatabaseManager | None
    transaction_manager: TransactionManager
    database_probe: DatabaseProbe
    audit_sink: AuditSink
    observability_tracer: ObservabilityTracer
    ops_tracker: OperationalMetricsTracker
    auth_verifier: AuthVerifier
    category_repository: CategoryRepository
    complaint_repository: ComplaintRepository
    assignment_repository: AssignmentRepository
    communication_repository: CommunicationRepository
    webhook_event_repository: WebhookEventRepository
    notification_repository: NotificationRepository
    citizen_challenge_repository: CitizenChallengeRepository
    worker_heartbeat_repository: WorkerHeartbeatRepository
    master_data_repository: MasterDataRepository
    policy_repository: PolicyRepository
    historical_repository: HistoricalRepository
    prediction_repository: PredictionRepository
    ai_provider: AIModelProvider
    stt_provider: SpeechToTextProvider
    embedding_provider: EmbeddingProvider
    embedding_service: EmbeddingService
    master_data_service: MasterDataService
    policy_service: PolicyService
    assignment_service: AssignmentEngineService
    historical_import_service: HistoricalImportService
    historical_retrieval_service: HistoricalRetrievalService
    duplicate_detection_service: DuplicateDetectionService
    incident_service: IncidentService
    sla_prediction_service: SLAPredictionService
    recurrence_prediction_service: RecurrencePredictionService
    prioritization_service: PrioritizationService
    ai_triage_service: AITriageService
    realtime_broker: RealtimeEventBroker
    telemetry_repository: TelemetryRepository
    observability_service: ObservabilityService
    notification_service: UnifiedNotificationService
    department_webhook_delivery_repository: DepartmentWebhookDeliveryRepository
    department_webhook_dispatcher: DepartmentWebhookDispatcher
    complaint_service: ComplaintService
    complaint_workflow_service: ComplaintWorkflowService
    intake_service: UnifiedChannelIntakeService
    conversation_store: ConversationStore
    whatsapp_conversation_store: ConversationStore
    telegram_handler: TelegramUpdateHandler
    telegram_adapter: TelegramBotAdapter
    whatsapp_transport: WhatsAppCloudTransport | None
    whatsapp_handler: WhatsAppUpdateHandler
    whatsapp_adapter: WhatsAppCloudAdapter

    async def aclose(self) -> None:
        """Release managed database connection pools on shutdown."""
        if self.database_manager is not None:
            await self.database_manager.dispose()


def _build_whatsapp_transport(settings: Settings) -> WhatsAppCloudTransport | None:
    if not settings.whatsapp_enabled or settings.whatsapp_provider == "disabled":
        return None
    if settings.whatsapp_provider == "cloud_api":
        return HttpxWhatsAppTransport(
            access_token=settings.whatsapp_access_token,
            phone_number_id=settings.whatsapp_phone_number_id,
            api_version=settings.whatsapp_api_version,
            base_url=settings.whatsapp_api_base_url,
            timeout_seconds=settings.whatsapp_request_timeout_seconds,
            max_retries=settings.whatsapp_max_retries,
        )
    return MockWhatsAppTransport()


def _build_telegram_notification_dispatcher(
    settings: Settings,
) -> TelegramDispatchCallable | None:
    if (
        settings.environment == Environment.TEST
        or not settings.is_telegram_configured
        or settings.telegram_bot_token is None
    ):
        return None
    token = settings.telegram_bot_token.get_secret_value().strip()
    if not token:
        return None

    from telegram import Bot

    bot: Bot | None = None

    async def _dispatch(recipient_ref: str, body: str) -> str | None:
        nonlocal bot
        if bot is None:
            bot = Bot(token=token)
        sent = await bot.send_message(chat_id=int(recipient_ref), text=body)
        return str(sent.message_id)

    return _dispatch


def build_default_container(settings: Settings) -> ServiceContainer:
    """Wire persistence adapters explicitly according to Settings.resolved_persistence_backend."""
    clock = SystemClock()
    backend = settings.resolved_persistence_backend
    ops_tracker = OperationalMetricsTracker()

    database_manager: DatabaseManager | None
    transaction_manager: TransactionManager
    database_probe: DatabaseProbe
    audit_sink: AuditSink
    category_repository: CategoryRepository
    complaint_repository: ComplaintRepository
    assignment_repository: AssignmentRepository
    communication_repository: CommunicationRepository
    webhook_event_repository: WebhookEventRepository
    notification_repository: NotificationRepository
    citizen_challenge_repository: CitizenChallengeRepository
    worker_heartbeat_repository: WorkerHeartbeatRepository
    master_data_repository: MasterDataRepository
    policy_repository: PolicyRepository
    historical_repository: HistoricalRepository
    prediction_repository: PredictionRepository
    conversation_store: ConversationStore
    whatsapp_conversation_store: ConversationStore
    telemetry_repository: TelemetryRepository
    department_webhook_delivery_repository: DepartmentWebhookDeliveryRepository
    schema_dimensions: int

    if backend == "postgres":
        database_manager = DatabaseManager(settings)
        transaction_manager = database_manager
        database_probe = PostgreSQLDatabaseProbe(database_manager)
        audit_sink = PostgreSQLAuditSink(database_manager)
        category_repository = PostgreSQLCategoryRepository(database_manager)
        complaint_repository = PostgreSQLComplaintRepository(database_manager)
        assignment_repository = PostgreSQLAssignmentRepository(database_manager)
        communication_repository = PostgreSQLCommunicationRepository(database_manager)
        webhook_event_repository = PostgreSQLWebhookEventRepository(database_manager)
        notification_repository = PostgreSQLNotificationRepository(database_manager)
        citizen_challenge_repository = PostgreSQLCitizenChallengeRepository(database_manager)
        worker_heartbeat_repository = PostgreSQLWorkerHeartbeatRepository(database_manager)
        master_data_repository = PostgreSQLMasterDataRepository(database_manager)
        policy_repository = PostgreSQLPolicyRepository(database_manager)
        historical_repository = PostgreSQLHistoricalRepository(
            database_manager,
            schema_dimensions=PGVECTOR_EMBEDDING_DIMENSIONS,
        )
        prediction_repository = PostgreSQLPredictionRepository(database_manager)
        telemetry_repository = PostgreSQLTelemetryRepository(database_manager)
        department_webhook_delivery_repository = PostgreSQLDepartmentWebhookDeliveryRepository(
            database_manager
        )
        conversation_store = PostgreSQLConversationStore(
            database_manager,
            channel=Channel.TELEGRAM,
            ttl_seconds=settings.telegram_conversation_ttl_seconds,
        )
        whatsapp_conversation_store = PostgreSQLConversationStore(
            database_manager,
            channel=Channel.WHATSAPP,
            ttl_seconds=settings.whatsapp_conversation_ttl_seconds,
        )
        schema_dimensions = PGVECTOR_EMBEDDING_DIMENSIONS
    else:
        database_manager = None
        transaction_manager = NoOpTransactionManager()
        database_probe = InMemoryDatabaseProbe()
        audit_sink = InMemoryAuditSink()
        category_repository = InMemoryCategoryRepository(resolve_category_catalogue(settings))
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
        conversation_store = InMemoryConversationStore()
        whatsapp_conversation_store = InMemoryConversationStore()
        telemetry_repository = InMemoryTelemetryRepository()
        department_webhook_delivery_repository = InMemoryDepartmentWebhookDeliveryRepository()
        schema_dimensions = settings.embedding_dimensions

    observability_tracer: ObservabilityTracer = (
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
    auth_verifier = build_auth_verifier(settings, clock=clock)
    realtime_broker = RealtimeEventBroker(clock=clock)
    observability_service = ObservabilityService(
        telemetry_repo=telemetry_repository,
        settings=settings,
        clock=clock,
    )
    whatsapp_transport = _build_whatsapp_transport(settings)

    senders: dict[NotificationChannel, ExternalNotificationSender] = {
        NotificationChannel.IN_APP: InAppNotificationSender(),
        NotificationChannel.TELEGRAM: TelegramNotificationSender(
            dispatcher=_build_telegram_notification_dispatcher(settings)
        ),
        NotificationChannel.WHATSAPP: WhatsAppNotificationSender(whatsapp_transport),
        NotificationChannel.EMAIL: EmailNotificationSender(),
        NotificationChannel.SMS: SMSNotificationSender(),
    }
    notification_service = UnifiedNotificationService(
        repository=notification_repository,
        audit_sink=audit_sink,
        clock=clock,
        settings=settings,
        senders=senders,
        policy_repository=policy_repository,
        master_data_repository=master_data_repository,
        realtime_broker=realtime_broker,
        on_failure_callback=ops_tracker.record_notification_failure,
    )
    department_webhook_dispatcher = DepartmentWebhookDispatcher(
        delivery_repo=department_webhook_delivery_repository,
        master_repo=master_data_repository,
        clock=clock,
        settings=settings,
        observability_service=observability_service,
    )

    ai_provider = build_ai_provider(settings)
    stt_provider = build_stt_provider(settings)
    sentiment_analyzer = SentimentAnalyzer(settings=settings, clock=clock)
    embedding_provider = build_embedding_provider(settings)
    embedding_service = EmbeddingService(
        provider=embedding_provider,
        audit_sink=audit_sink,
        clock=clock,
        settings=settings,
        tracer=observability_tracer,
        schema_dimensions=schema_dimensions,
    )
    master_data_service = MasterDataService(
        master_repo=master_data_repository,
        legacy_category_repo=category_repository,
        audit_sink=audit_sink,
        clock=clock,
        settings=settings,
        transaction_manager=transaction_manager,
    )
    policy_service = PolicyService(
        master_repo=master_data_repository,
        policy_repo=policy_repository,
        audit_sink=audit_sink,
        clock=clock,
        settings=settings,
        transaction_manager=transaction_manager,
    )
    historical_import_service = HistoricalImportService(
        historical_repo=historical_repository,
        embedding_service=embedding_service,
        audit_sink=audit_sink,
        clock=clock,
        settings=settings,
        master_repo=master_data_repository,
        legacy_category_repo=category_repository,
        transaction_manager=transaction_manager,
        schema_dimensions=schema_dimensions,
    )
    historical_retrieval_service = HistoricalRetrievalService(
        historical_repo=historical_repository,
        embedding_service=embedding_service,
        audit_sink=audit_sink,
        clock=clock,
        settings=settings,
        complaint_repo=complaint_repository,
        tracer=observability_tracer,
    )
    duplicate_detection_service = DuplicateDetectionService(
        complaint_repo=complaint_repository,
        historical_repo=historical_repository,
        embedding_service=embedding_service,
        audit_sink=audit_sink,
        clock=clock,
        settings=settings,
        tracer=observability_tracer,
    )
    incident_service = IncidentService(
        historical_repo=historical_repository,
        complaint_repo=complaint_repository,
        audit_sink=audit_sink,
        clock=clock,
        transaction_manager=transaction_manager,
    )
    sla_prediction_service = SLAPredictionService(
        prediction_repo=prediction_repository,
        complaint_repo=complaint_repository,
        audit_sink=audit_sink,
        clock=clock,
        settings=settings,
        master_repo=master_data_repository,
        transaction_manager=transaction_manager,
        tracer=observability_tracer,
    )
    recurrence_prediction_service = RecurrencePredictionService(
        prediction_repo=prediction_repository,
        historical_repo=historical_repository,
        clock=clock,
        settings=settings,
        master_repo=master_data_repository,
    )
    prioritization_service = PrioritizationService(
        prediction_repo=prediction_repository,
        historical_repo=historical_repository,
        sla_service=sla_prediction_service,
        recurrence_service=recurrence_prediction_service,
        audit_sink=audit_sink,
        clock=clock,
        settings=settings,
        transaction_manager=transaction_manager,
    )
    ai_triage_service = AITriageService(
        provider=ai_provider,
        master_repo=master_data_repository,
        legacy_category_repo=category_repository,
        policy_service=policy_service,
        audit_sink=audit_sink,
        clock=clock,
        settings=settings,
        tracer=observability_tracer,
        historical_retrieval_service=historical_retrieval_service,
        observability_service=observability_service,
    )
    assignment_service = AssignmentEngineService(
        complaint_repository=complaint_repository,
        assignment_repository=assignment_repository,
        master_data_repository=master_data_repository,
        audit_sink=audit_sink,
        clock=clock,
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
        clock=clock,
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
        clock=clock,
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
        clock=clock,
        settings=settings,
        ai_triage_service=ai_triage_service,
    )
    telegram_handler = TelegramUpdateHandler(
        complaint_service=complaint_service,
        conversation_store=conversation_store,
        clock=clock,
        settings=settings,
        ai_triage_service=ai_triage_service,
        intake_service=intake_service,
    )
    telegram_reply_sender = (
        PTBBotReplySender(bot_token=settings.telegram_bot_token)
        if (
            settings.environment != Environment.TEST
            and settings.is_telegram_configured
            and settings.telegram_bot_token is not None
        )
        else None
    )
    telegram_adapter = TelegramBotAdapter(
        handler=telegram_handler,
        bot_token=settings.telegram_bot_token,
        reply_sender=telegram_reply_sender,
        stt_provider=stt_provider,
        settings=settings,
    )
    whatsapp_handler = WhatsAppUpdateHandler(
        intake_service=intake_service,
        conversation_store=whatsapp_conversation_store,
        webhook_repo=webhook_event_repository,
        notification_repo=notification_repository,
        clock=clock,
        settings=settings,
    )
    whatsapp_adapter = WhatsAppCloudAdapter(
        handler=whatsapp_handler,
        transport=whatsapp_transport,
    )
    return ServiceContainer(
        settings=settings,
        clock=clock,
        database_manager=database_manager,
        transaction_manager=transaction_manager,
        database_probe=database_probe,
        audit_sink=audit_sink,
        observability_tracer=observability_tracer,
        ops_tracker=ops_tracker,
        auth_verifier=auth_verifier,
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
        ai_provider=ai_provider,
        stt_provider=stt_provider,
        embedding_provider=embedding_provider,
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
        telemetry_repository=telemetry_repository,
        observability_service=observability_service,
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
