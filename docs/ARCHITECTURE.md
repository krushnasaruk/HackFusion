# HackFusion System Architecture (Phases 1–8)

## Overview

HackFusion is a single-backend, multi-channel grievance redressal ecosystem.
Phase 1 established the FastAPI skeleton, DI container, security helpers, canonical complaint IDs
(`HF-YYYY-XXXXXXXX`), and `AI_SYSTEM` audit contracts.
Phase 2 added reusable channel-agnostic grievance services and the **Telegram** intake adapter.
Phase 3 added durable **PostgreSQL + Alembic** persistence across restarts.
Phase 4 adds institutional master-data tables, strict CSV validation/import pipelines, versioned
deterministic safety/policy gating, immutable policy decision auditing, and RBAC API endpoints.
Phase 5 adds controlled AI grievance understanding and triage via a provider-independent
`AIModelProvider` layer, a finite **LangGraph** workflow, bounded clarification loops, mandatory
`PolicyService` gating, Telegram `/triage`, `POST /api/v1/ai/triage`, and `AI_SYSTEM` audit trails.
Phase 6 introduces institutional memory via **PostgreSQL `pgvector`** (`vector(384)` with HNSW
`vector_cosine_ops`), provider-independent `EmbeddingProvider` / `EmbeddingService`, seeded
800-row synthetic historical data ingestion (`is_synthetic=true`), grounded historical RAG evidence
synthesis, explainable multi-signal duplicate detection (`LIKELY_DUPLICATE`, `RELATED_INCIDENT`,
`SIMILAR_BUT_DISTINCT`, `INSUFFICIENT_EVIDENCE`), and advisory-locked non-destructive incident
grouping.
Phase 7 adds **Predictive Intelligence & Proactive Grievance Management**: leak-free chronological SLA
modeling (comparing baselines vs gradient boosting / XGBoost), recurrence & trend analytics,
department workload intelligence with sample-size sufficiency guards, PSI drift monitoring, and
deterministic proactive escalation recommendations requiring explicit human authorization.
Phase 8 delivers **Multi-Channel Integration, Unified Officer & Citizen Portals, Notifications,
Real-Time Updates & Operational Readiness**: unified channel intake shared across Telegram and
Meta **WhatsApp Cloud API** (`X-Hub-Signature-256` HMAC verification, idempotency, delivery receipts),
privacy-aware multi-channel `UnifiedNotificationService`, officer action & citizen dispute/reopen
workflows (`0006_phase8_multichannel_ops`), authenticated role/ownership-scoped SSE/WebSockets,
`RateLimitMiddleware`, HS256 JWT `SignedTokenAuthVerifier`, optional PII-scrubbed Langfuse tracing,
background worker execution (`app.worker`), `GET /api/v1/ops/status`, and the Next.js portal (`frontend/`).

## Layering & Dependency Rule

Dependencies strictly flow inward so business logic, master-data validation, and deterministic
policy rules remain independent of HTTP transport, messaging SDKs, and LLM/embedding/ML providers:

```text
api (FastAPI routers including /ai/triage, /historical, /incidents, /analytics, /recommendations, RBAC, DI)
channels/telegram (PTB adapter, manual /start + AI /triage state machine, i18n)
  ├── ai (AITriageService, LangGraph StateGraph orchestration, AIModelProvider, prompt registry, post-policy RAG hook)
  ├── historical (HistoricalImportService, HistoricalRetrievalService, DuplicateDetectionService, IncidentService, CSV importer)
  ├── prediction (Point-in-time non-PII features, chronological training/evaluation, SLAPredictionService, RecurrencePredictionService, PrioritizationService, SHA-256 artifact registry)
  ├── embeddings (EmbeddingProvider, MockEmbeddingProvider, UnavailableEmbeddingProvider, EmbeddingService)
  ├── services (HealthService, ComplaintService, MasterDataService, PolicyService)
  ├── policy (DeterministicPolicyEngine, PolicyAction, PolicyDecision, privacy helpers)
  ├── master_data (strict CSV header/row/reference validator & dry-run builder)
  ├── schemas (HTTP DTOs, AI triage DTOs, historical/incident DTOs, prediction/analytics DTOs, CSV summary DTOs, policy/complaint DTOs)
  ├── infrastructure (PostgreSQL + pgvector repositories/sessions/audit, prediction stores, StructuredLocalTracer + InMemory)
  ├── database (DatabaseManager, pg_advisory_xact_lock, TransactionManager, Core tables)
  ├── interfaces (ComplaintRepository, MasterDataRepository, PolicyRepository, HistoricalRepository, PredictionRepository, AuditSink, AuthVerifier)
  └── core (config, logging + secret scrubbing, middleware, errors, security/masking)
        └── models (enums, canonical IDs, AuditEntry, ComplaintRecord, MasterData, Historical & Prediction records)
```

## Phase 3 Lock Verification & Upgrade (`backend/app/database/engine.py`)

- Inspection prior to Phase 4 identified that `DatabaseManager.advisory_lock()` originally used
  session-level `pg_advisory_lock` / `pg_advisory_unlock` on a second checked-out connection.
- Upgraded `DatabaseManager.transaction()` to use SQLAlchemy SAVEPOINTs (`begin_nested()`) when nested
  inside an ambient transaction, and upgraded `DatabaseManager.advisory_lock()` to bind
  **transaction-scoped** `pg_advisory_xact_lock` directly to the enclosing transaction.
- PostgreSQL guarantees automatic release of `pg_advisory_xact_lock` on commit, rollback,
  exceptions, `asyncio.CancelledError`, and disconnects without pooled connection lock leaks.

## Phase 4 Master Data, CSV Ingestion & Policy Schema (`0002_phase4_master_data`)

- **`grievance_categories`**: Authoritative category/subcategory catalogue enforcing valid
  `(category_code, subcategory_code)` uniqueness, explicit boolean policy flags, SLA bounds
  (`1..365`), and DB check constraint `ck_grievance_categories_sensitive_safety` ensuring sensitive
  categories always require human review and disable auto-resolution. Starts empty until official
  CSVs are imported; legacy `categories` remains preserved for Phase 2/3 complaints.
- **`departments`**: Institutional directory keyed by unique `department_code` with `jurisdiction`,
  optional `taluka`, synthetic `contact_channel_metadata`, and non-operational `mock_webhook_endpoint`
  metadata.
- **`category_department_mappings`**: Deterministic mapping between categories and departments with
  partial unique indexes preventing duplicate active mappings (`ix_cat_dept_map_active_unique`) and
  guaranteeing at most one active primary department per category (`ix_cat_dept_map_single_primary`).
- **`policy_versions` & `policy_decisions`**: Immutable versioned policy configs (`2026.1.0` baseline)
  and immutable policy decisions (`trg_policy_decisions_immutable` trigger + `never_auto_reject` and
  `sensitive_guard` DB constraints). Historical decisions remain unchanged when new versions deploy.

## Deterministic Policy & Safety Invariants (`backend/app/policy/`)

`DeterministicPolicyEngine` serves as the backend authority independent of LLMs:

1. **Sensitive Grievances**: Mandatory human review; automatic closure and rejection forbidden.
2. **Identity Hiding**: Restricted identity exposure and automatic identifier masking in summaries
   and audit logs (RBAC accountability retained; absolute mathematical anonymity is not claimed).
3. **Unknown/Inactive Categories**: Fail closed to human review without guessing departments or routes.
4. **Confidence Thresholds**: Missing or below-threshold classification confidence (`None` or
   `< confidence_threshold`) requires human review and disables automation.
5. **Deterministic Department Routing**: Resolves primary/priority mappings constrained by
   `jurisdiction` and optional `taluka`; missing matches fail closed without inventing departments.
6. **No Automated Rejection**: `"auto_reject_complaint"` is unconditionally in `blocked_actions` at
   both Pydantic model, engine, and PostgreSQL JSONB check constraint layers.
7. **Safe Resolution Gate**: Automated resolution remains disabled unless a non-sensitive active
   category explicitly enables it and all routing and confidence gates pass.

## Policy Auditing & Complaint Service Integration

- `PolicyService.evaluate(...)` persists `policy_decisions` and records an append-only `AuditEntry`
  using `ActorType.SYSTEM` (`component_id="deterministic_policy_engine"`), preserving separate AI
  component identity when `ActorType.AI_SYSTEM` requests evaluation, and excluding raw descriptions.
- `ComplaintService.create_complaint(...)` executes deterministic policy evaluation inside the same
  database transaction as complaint creation while preserving canonical `HF-YYYY-XXXXXXXX` IDs,
  submitter confirmation, `channel_identity_verified=False`, and Telegram state workflows.

## Phase 5 Controlled AI Triage & LangGraph Architecture (`backend/app/ai/`)

- **Control Principle**: **AI recommends -> Deterministic `PolicyService` evaluates -> Authorized Backend Service executes**.
  The AI workflow never approves, submits, assigns, resolves, rejects, or closes complaints and
  never bypasses human-review or identity-protection rules.
- **Provider Abstraction (`app/ai/providers/`)**:
  - `AIModelProvider` enforces strict JSON/Pydantic extraction and classification contracts with
    explicit error normalization (`AIProviderUnavailableError`, `AIProviderTimeoutError`,
    `AIProviderInvalidOutputError`) and prompt/HTML/SQL/URL injection rejection via
    `validate_safe_model_text`.
  - `MockAIModelProvider` provides deterministic, credential-free EN/HI/MR inference plus explicit
    fault-injection modes for testing without external API keys.
- **Finite LangGraph StateGraph (`app/ai/orchestration/`)**:
  - Graph sequence: `detect_language -> extract_grievance -> [classify_category | fallback_end] -> validate_and_check_missing -> [clarification -> END | evaluate_policy] -> [human_review_check -> END | policy_failed_end]`.
  - Bounded `ai_request_timeout_seconds`, `ai_max_retries`, and `ai_max_clarifications`; never
    repeats already-asked clarification fields; fails safely into manual guided intake on exhausted
    provider failures; fails CLOSED when `PolicyService` is unavailable.
  - Category classification is strictly validated against active institutional master data—unlisted
    or inactive suggestions are discarded cleanly and escalate to human review.
- **Telegram `/triage` & `CLARIFICATION` Persistence (`0003_phase5_clarification`)**:
  - Preserves legacy `/start` manual flow verbatim while `/triage` enables EN/HI/MR AI triage,
    single-question `CLARIFICATION` persistence in `conversation_sessions`, and AI-enriched review
    cards showing original complaint, AI summary, category, location, urgency, and policy review
    warnings prior to explicit citizen confirmation.
- **Audit & Local Telemetry (`app/ai/services/` & `app/infrastructure/observability.py`)**:
  - Every AI triage execution records an immutable `ActorType.AI_SYSTEM` (`component_id="ai_triage_service"`)
    audit entry correlating `execution_id`, `trace_id`, `policy_decision_id`, `confidence_source`,
    and token counts without raw complaints, prompts, or secrets.
  - `StructuredLocalTracer` records sanitized Langfuse-compatible spans when
    `OBSERVABILITY_ENABLED=true`, with zero external network calls or cloud credentials required.

## Phase 6 Historical Intelligence, pgvector RAG & Duplicate Incidents (`0004_phase6_pgvector_incidents`)

- **Core Principle**: **Historical evidence informs decisions; it does not make decisions.**
  Historical retrieval and duplicate detection never merge, delete, reject, resolve, or close
  complaints automatically. All authoritative triage/safety decisions remain under
  `PolicyService` and authorized officers/supervisors/admins.
- **pgvector Schema & HNSW Indexing (`0004_phase6_pgvector_incidents`)**:
  - Enables `CREATE EXTENSION IF NOT EXISTS vector` (verified `pgvector 0.6.2` on PostgreSQL `16.2`).
  - Adds `historical_imports` (batch checksum idempotency & audit), `historical_cases` (with
    explicit `is_synthetic`, `is_sensitive`, `content_hash`, resolution outcome metadata),
    `historical_case_embeddings` (`vector(384)` + HNSW `vector_cosine_ops` index),
    `complaint_embeddings` (`vector(384)` + HNSW `vector_cosine_ops` index), `incidents`,
    `incident_complaints` (`UNIQUE (incident_id, complaint_id)`), and `duplicate_candidates`.
  - Both embedding tables enforce model/dimension consistency and store `content_hash` so unchanged
    records are skipped during incremental rebuilds (`POST /api/v1/admin/embeddings/rebuild`).
- **Provider-Independent Embeddings (`app/embeddings/`)**:
  - `EmbeddingService` wraps `EmbeddingProvider` with bounded batch chunking, timeout enforcement,
    dimension validation (`384` active default), fail-closed behavior via
    `UnavailableEmbeddingProvider`, and `ActorType.AI_SYSTEM` audit logging without raw text.
  - `MockEmbeddingProvider` supplies deterministic semantic-axis + hashed trigram EN/HI/MR vectors
    for reproducible local development/testing without external model weights.
- **RAG Retrieval & Un-trusted Content Safety (`app/historical/services/retrieval_service.py`)**:
  - `HistoricalRetrievalService` executes cosine similarity retrieval via pgvector (`1 - cosine_distance`),
    evaluates geographic (`locality`, `landmark`, `jurisdiction`, `taluka`) and category alignment
    without hiding cross-locality evidence, masks sensitive narratives (`[Confidential ...]`),
    sanitizes untrusted historical descriptions against HTML/script/prompt injection markers, and
    attaches cited `source_case_ids` plus explicit non-guarantee disclaimers.
  - `AITriageService` invokes RAG post-policy only for staff/supervisor/admin callers; `Role.STUDENT`
    responses receive `historical_evidence=None` on `POST /api/v1/ai/triage`.
- **Explainable Duplicate Detection & Non-Destructive Incident Grouping (`duplicate_detection_service.py`, `incident_service.py`)**:
  - `DuplicateDetectionService` combines normalized semantic, geographic, category, and temporal
    signals into bounded outcomes (`LIKELY_DUPLICATE`, `RELATED_INCIDENT`, `SIMILAR_BUT_DISTINCT`,
    `INSUFFICIENT_EVIDENCE`) with explicit officer confirmation required (`auto_merged_or_rejected=False`).
  - `IncidentService` serializes complaint-linking mutations under `pg_advisory_xact_lock`,
    keeps every individual `HF-YYYY-XXXXXXXX` complaint record, status, and history intact, masks
    reporter references in incident member views, and audits all links/unlinks.

## Phase 7 Predictive Intelligence & Proactive Governance (`0005_phase7_predictive`)

- **Core Principle**: Predictive analytics assists human officers and never replaces policy gates or
  human authorization. Predictions (`sla_breach_probability`, `predicted_resolution_days`) are
  always separated from factual state (`is_already_overdue`), and synthetic-trained models always
  surface `is_experimental=true`.
- **Database Schema (`0005_phase7_predictive`)**:
  - Adds `predictive_model_runs` (single active partial unique index, versioned metrics JSONB, SHA-256
    checksum, `dataset_origin`, `is_experimental`), `complaint_sla_predictions` (per-complaint forecast
    logs storing sanitized non-PII `feature_snapshot`), and `proactive_recommendations` (DB constraint
    `ck_proactive_recommendations_human_auth_required` forcing `requires_human_authorization IS TRUE`).
- **Leak-Free Point-in-Time Features & Honest Chronological Evaluation (`app/prediction/`)**:
  - `extract_point_in_time_features` filters strictly to `historical.reported_at < cutoff` and
    `resolved_at <= cutoff`, rejecting identifiers/PII/prose via `FORBIDDEN_PII_FEATURE_KEYS`.
  - `train_and_evaluate_sla_models` executes chronological 60/20/20 splitting and compares four
    candidates (`median_heuristic_baseline`, `ridge_logistic_baseline`, `hist_gradient_boosting`,
    `xgboost`) across MAE, RMSE, precision, recall, F1, ROC-AUC, Brier score, and 5-bin ECE
    calibration before persisting SHA-256 verified artifacts loaded via `ModelArtifactRegistry`.
  - Cold-start/sparse departments or categories below `prediction_min_historical_samples` refuse
    unreliable prediction (`prediction_status=insufficient_data`, `risk_level=insufficient_evidence`).
- **Deterministic Proactive Escalation (`prioritization_service.py`)**:
  - Enforces non-negotiable Phase 4/7 rules: zero auto-reject, zero auto-close, zero auto-resolve of
    sensitive grievances, zero autonomous policy/department mutations, mandatory `SUPERVISOR`/`ADMIN`
    role approval for escalation & department workload reviews, and full `ActorType.AI_SYSTEM` +
    `ActorType.USER` audit trails.

## Phase 8 Multi-Channel Unification, Portals & Operational Safety (`0006_phase8_multichannel_ops`)

- **Single Intake Pipeline (`app/channels/intake_service.py`)**: Both Telegram and WhatsApp route validation, AI triage (`AITriageService`), policy evaluation (`PolicyService`), explicit submitter confirmation, canonical `HF-YYYY-XXXXXXXX` issuance, and status tracking through shared `ComplaintService`.
- **WhatsApp Business Cloud API (`app/channels/whatsapp/`)**: Verifies `GET` challenge tokens and `POST` `X-Hub-Signature-256` HMAC headers against raw bytes, deduplicates replayed `wamid` webhooks atomically via `webhook_events`, retries `429`/`5xx` API responses cleanly, updates notification statuses from Meta `statuses[]` webhooks, and notifies citizens in EN/HI/MR when unsupported media/voice attachments arrive.
- **Privacy-Aware Notifications (`app/notifications/`)**: `UnifiedNotificationService` dispatches In-App, Telegram, and approved-template WhatsApp notifications (with future Email/SMS adapters cleanly stubbed), redacting descriptions and identities whenever complaint policy flags sensitive/identity-hiding protection, honoring `notification_preferences`, deduplicating by idempotency keys, and recording delivery audits.
- **Officer Management & Citizen Dispute Lifecycle (`ComplaintWorkflowService`)**: Separates `staff_only` internal/escalation notes cleanly from `citizen_visible` updates in `complaint_communications`, supports citizen clarification replies, resolution confirmation vs dispute reopening (`REOPENED`, incrementing `dispute_count` with immutable audits), department-scoped RBAC checks, and supervisor closure safeguards for sensitive cases.
- **Real-Time & Operational Readiness (`app/realtime/`, `app/ops/`, `frontend/`)**: Authenticated SSE (`/api/v1/events/stream` with `Last-Event-ID` cursor replay) and WebSocket (`/api/v1/ws/events`) strictly enforce citizen ownership and department filtering; `RateLimitMiddleware` protects endpoints; `LangfuseCompatibleTracer` strips sensitive keys/narratives prior to local retention or optional remote batch export; `frontend/` Next.js App Router provides the role-guarded Officer Command, Supervisor Command Center, and Citizen Tracker UIs.

## Temporary Scope & External Integration Notes

- **Source CSV Datasets & Experimental SLA Benchmark**: Neither `grievance_category_master.csv` nor
  `department_directory.csv` is present in the repository; `TEMPORARY_CATEGORY_CATALOGUE` remains
  active until official CSVs are imported via `POST /api/v1/admin/master-data/import`. Phase 6's
  `mock_grievance_history.csv` (`800` rows) and Phase 7's `mock_sla_training_supplement.csv` (`500`
  rows) remain explicitly synthetic benchmark fixtures (`is_experimental=true`).
- **External Provider Verification Scope**: All automated test suites verify real local PostgreSQL 16 +
  `pgvector` persistence, FastAPI/Next.js endpoints, SSE/WebSockets, HMAC signature verification, and
  End-to-End Scenarios A–F using deterministic `MockAIModelProvider`, `MockEmbeddingProvider`, and
  `MockWhatsAppTransport`. Live external Meta Cloud API, Telegram Cloud delivery, and Langfuse Cloud
  exports require operator credentials and staging verification (see [docs/DEPLOYMENT.md](DEPLOYMENT.md)).
