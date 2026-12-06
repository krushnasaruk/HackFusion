# HackFusion

Autonomous multi-agent AI grievance redressal ecosystem designed around a unified FastAPI backend, PostgreSQL + pgvector persistence (Supabase PostgreSQL compatible), deterministic institutional policy gates, LangGraph orchestration, Langfuse observability, and multi-channel intake (Telegram first, WhatsApp later, and a centralized React/Next.js web dashboard).

> **Current Stage:** Phase 8 — Multi-Channel Integration, Unified Officer & Citizen Portals, Notifications, Real-Time Updates & Production Readiness (Complete through Phases 1–8).
> Voice/audio grievance transcription remains a separate future extension beyond text-first channels; external Meta WhatsApp, Telegram, Langfuse Cloud, and managed cloud hosting require deployment-time credentials and environment verification.

## Repository Structure

```text
HackFusion/
├── .env.example
├── .gitignore
├── docker-compose.yml            # Full-stack Postgres+pgvector, Backend API, Worker & Frontend reference
├── PHASE_1_REPORT.md ... PHASE_8_REPORT.md
├── README.md
├── datasets/
│   ├── DATA_DICTIONARY.md
│   ├── mock_grievance_history.csv       # 800-row Phase 6 synthetic RAG corpus (is_synthetic=true, zero PII)
│   └── mock_sla_training_supplement.csv # 500-row Phase 7 synthetic SLA backlog corpus (is_synthetic=true, zero PII)
├── docs/
│   ├── ARCHITECTURE.md
│   └── DEPLOYMENT.md                    # Hosting compatibility assessment, WhatsApp/Langfuse/Supabase checklists & backups
├── scripts/
│   ├── generate_mock_grievance_history.py
│   ├── generate_mock_sla_supplement.py
│   └── train_sla_model.py
├── frontend/                            # Next.js (App Router) + TypeScript + Tailwind Officer Command & Citizen Portal
│   ├── Dockerfile
│   ├── package.json
│   └── src/
│       ├── app/                         # /login, /dashboard, /dashboard/complaints/[id], /incidents, /supervisor, /track
│       ├── components/                  # AppShell (SSE + Notification Drawer + RBAC nav), Status/Risk badges
│       └── lib/                         # Typed FastAPI client, AuthProvider + live SSE reconnect hook
└── backend/
    ├── Dockerfile
    ├── alembic.ini
    ├── alembic/                 # Async Alembic environment and migrations (0001 through 0006)
    ├── pyproject.toml
    ├── requirements.txt
    ├── requirements-dev.txt
    ├── app/
    │   ├── ai/                  # Provider-independent LLM layer, LangGraph triage workflow, prompts, AITriageService
    │   ├── api/                 # FastAPI v1 routers (auth, staff/citizen workflows, sse/ws realtime, notifications, ops)
    │   ├── core/                # Config, logging + secret scrubbing, RateLimitMiddleware, JWT/HMAC security
    │   ├── models/              # Enums, canonical IDs, AuditEntry, ComplaintRecord, Phase 4–8 domain models
    │   ├── embeddings/          # Provider-independent EmbeddingProvider, MockEmbeddingProvider, EmbeddingService
    │   ├── historical/          # Historical CSV importer, RAG retrieval, duplicate detection, IncidentService
    │   ├── notifications/       # Channel-agnostic UnifiedNotificationService, privacy-masked EN/HI/MR templates, transports
    │   ├── ops/                 # OperationalMetricsTracker for AI, webhook, notification, SLA, worker health
    │   ├── prediction/          # Point-in-time non-PII features, chronological ML training, SLA/recurrence/prioritization services
    │   ├── realtime/            # Authenticated role/ownership/department-scoped SSE & WebSocket event broker
    │   ├── master_data/         # Strict CSV header/row/reference validator & dry-run parser
    │   ├── policy/              # LLM-independent DeterministicPolicyEngine & safety invariants
    │   ├── schemas/             # Pydantic HTTP/service/AI/historical/incident/prediction/Phase 8 workflow DTOs
    │   ├── services/            # HealthService, ComplaintService, ComplaintWorkflowService, MasterDataService, PolicyService
    │   ├── interfaces/          # Protocol abstractions for DI
    │   ├── infrastructure/      # PostgreSQL + pgvector stores, LangfuseCompatibleTracer, SignedTokenAuthVerifier
    │   ├── database/            # Async SQLAlchemy engine, pg_advisory_xact_lock, TransactionManager
    │   ├── channels/
    │   │   ├── intake_service.py # UnifiedChannelIntakeService shared across all intake channels
    │   │   ├── telegram/         # Multilingual manual (/start) & AI-assisted (/triage) Telegram intake adapter
    │   │   └── whatsapp/         # Meta Cloud API HMAC webhook, idempotency, template/retry transport & intake adapter
    │   ├── worker.py            # Graceful background worker (notification retries, SLA refresh, Langfuse flush)
    │   └── main.py              # FastAPI application factory and ASGI entrypoint
    └── tests/
        ├── conftest.py
        ├── unit/
        └── integration/
```

## Implemented Capabilities (Through Phase 8)

- **Health & Readiness Endpoints**: `GET /health` (liveness), `GET /api/v1/health`, `GET /api/v1/health/ready` (`200` when PostgreSQL responds to `SELECT 1`, `503` when unreachable or misconfigured without leaking DSN secrets), `GET /api/v1/meta`, `GET /api/v1/auth/context`.
- **Durable PostgreSQL Persistence & Migrations**:
  - Versioned Alembic schema: `0001_initial_schema` (`categories`, `complaints`, `conversation_sessions`, immutable `audit_logs`) and additive `0002_phase4_master_data` (`grievance_categories`, `departments`, `category_department_mappings`, `policy_versions`, immutable `policy_decisions`).
  - Transaction-scoped advisory locking (`pg_advisory_xact_lock`) preventing pooled connection lock leaks across commits, rollbacks, exceptions, and `asyncio.CancelledError`.
- **Institutional Master Data & CSV Ingestion Pipeline**:
  - Validated `grievance_category_master.csv`, `department_directory.csv`, and optional mappings CSV ingestion (`POST /api/v1/admin/master-data/validate` & `/import` restricted to `ADMIN`), supporting dry-run previews, atomic rollbacks, idempotent repeated imports, and `preserve_existing` vs `overwrite` conflict strategies.
  - RBAC-protected lookup endpoints (`GET /api/v1/categories`, `/api/v1/categories/{category_code}`, `/api/v1/departments`, `/api/v1/departments/{department_code}`) with pagination and jurisdiction/taluka filters.
- **Deterministic Policy & Safety Engine**:
  - Pure backend `DeterministicPolicyEngine` enforcing mandatory human review on sensitive/unknown/low-confidence cases, identity-hiding masking, deterministic primary department routing, hard blocking of automated grievance rejection, and versioned immutable `policy_decisions` + audit logs.
  - Endpoints: `POST /api/v1/policy/evaluate`, `GET /api/v1/policy/decisions/{decision_id}`, `GET /api/v1/policy/versions`, and `POST /api/v1/policy/versions` (`ADMIN` only).
- **Shared Complaint Service & Telegram Channel**:
  - Automatic deterministic policy evaluation atomically on complaint submission (`POST /api/v1/complaints` and multilingual `en`/`hi`/`mr` Telegram intake via `/start`), preserving canonical `HF-YYYY-XXXXXXXX` IDs, confirmation invariants, ownership isolation, and restart durability.
- **Controlled AI Triage & LangGraph Orchestration (Phase 5)**:
  - Provider-independent `AIModelProvider` contract with deterministic credential-free `MockAIModelProvider` for development/testing, bounded timeout/retry budgets (`ai_max_retries`, `ai_max_clarifications`), and fail-safe manual fallback.
  - Finite LangGraph `StateGraph` (`detect_language -> extract_grievance -> classify_category -> validate_and_check_missing -> clarification | evaluate_policy -> human_review_check`) executing strictly within **AI recommends -> Deterministic `PolicyService` evaluates -> Authorized Backend Service executes** without auto-submitting or auto-closing complaints.
  - `POST /api/v1/ai/triage` endpoint (RBAC-protected, non-mutating recommendations only), Telegram `/triage` AI intake with single-question `CLARIFICATION` persistence (`0003_phase5_clarification`), AI-enriched review card (confirm/edit/cancel), `AI_SYSTEM` audit trails, and sanitized local `StructuredLocalTracer` (Langfuse-compatible schema without external cloud keys).
- **Historical Intelligence, pgvector RAG, Duplicate Detection & Incident Grouping (Phase 6)**:
  - PostgreSQL `pgvector` extension (`vector(384)`) and HNSW `vector_cosine_ops` indexes via additive Alembic migration `0004_phase6_pgvector_incidents` across `historical_imports`, `historical_cases`, `historical_case_embeddings`, `complaint_embeddings`, `incidents`, `incident_complaints`, and `duplicate_candidates`.
  - Seeded synthetic benchmark generator (`scripts/generate_mock_grievance_history.py`) producing `800` explicitly marked synthetic records (`datasets/mock_grievance_history.csv`, `is_synthetic=true`, zero PII) plus `datasets/DATA_DICTIONARY.md`.
  - Provider-independent `EmbeddingProvider` + credential-free deterministic `MockEmbeddingProvider` + fail-closed `UnavailableEmbeddingProvider` + `EmbeddingService` (content-hash reuse and incremental/force rebuild via `POST /api/v1/admin/embeddings/rebuild` and `GET /api/v1/admin/embeddings/status`).
  - Admin historical ingestion (`POST /api/v1/admin/historical/validate`, `/import`, `GET /api/v1/admin/historical/imports`), staff historical lookup & RAG (`GET /api/v1/historical/cases`, `/cases/{historical_case_id}`, `POST /api/v1/historical/search`, `/compare`), explainable multi-signal duplicate detection (`POST /api/v1/complaints/{complaint_id}/duplicate-check`, `GET /api/v1/complaints/{complaint_id}/related`), and advisory-locked incident grouping (`GET`/`POST /api/v1/incidents`, `GET /api/v1/incidents/{incident_id}`, `GET`/`POST /api/v1/incidents/{incident_id}/complaints`, `DELETE /api/v1/incidents/{incident_id}/complaints/{complaint_id}`).
  - Post-policy RAG enrichment in `AITriageService` for authorized staff/supervisor/admin callers (stripped from `Role.STUDENT` responses on `POST /api/v1/ai/triage`), prompt-injection sanitization for untrusted historical text, and non-destructive incident grouping preserving every individual complaint ID, status, and history.
- **Predictive Intelligence & Proactive Grievance Management (Phase 7)**:
  - Additive Alembic migration `0005_phase7_predictive` creating `predictive_model_runs`, `complaint_sla_predictions`, and `proactive_recommendations` (with DB-enforced `requires_human_authorization IS TRUE`).
  - Bias-safe, point-in-time non-PII feature extractor (`feat-schema-1.0`) forbidding identifiers, user refs, or raw prose, enforcing strict chronological 60/20/20 train/validation/test splitting with zero future leakage.
  - Multi-model evaluation comparing `median_heuristic_baseline`, `ridge_logistic_baseline`, `hist_gradient_boosting`, and regularized `xgboost` across MAE, RMSE, precision, recall, F1, ROC-AUC, Brier score, ECE calibration, and PSI drift monitoring, saving SHA-256 checksum-verified experimental artifacts (`is_experimental=true` while trained on synthetic data).
  - RBAC-protected staff analytics and advisory endpoints (`GET /api/v1/analytics/sla`, `/departments`, `/trends`, `/drift` [Supervisor/Admin], `GET /api/v1/complaints/{complaint_id}/prediction`, `GET /api/v1/incidents/{incident_id}/risk`, `GET /api/v1/recommendations`, `POST /api/v1/recommendations/refresh`, `POST /api/v1/recommendations/{recommendation_id}/review`) distinguishing factual overdue status from predicted risk and refusing unreliable predictions when sample sizes are insufficient.
- **Multi-Channel Integration, Portals, Notifications & Operational Readiness (Phase 8)**:
  - Unified intake layer (`UnifiedChannelIntakeService`) shared across Telegram and Meta **WhatsApp Business Cloud API** (`GET`/`POST /api/v1/channels/whatsapp/webhook` with `X-Hub-Signature-256` HMAC validation, `MockWhatsAppTransport` + retry-bounded `HttpxWhatsAppTransport`, delivery status tracking, EN/HI/MR support, unsupported media fallback, and Postgres webhook idempotency via `0006_phase8_multichannel_ops`).
  - Channel-independent `UnifiedNotificationService` supporting In-App, Telegram, WhatsApp approved templates, and future Email/SMS adapters, strictly redacting sensitive grievance descriptions/identities and respecting user channel preferences (`/api/v1/notifications`, `/preferences`).
  - Complete officer & citizen backend workflows (`/api/v1/staff/dashboard/summary`, `/staff/complaints`, `/staff/complaints/{id}`, assign, status, staff-only internal notes, clarification request/response, resolution propose/confirm/dispute reopening, escalation) preserving sensitive human closure gates and full audit logs.
  - Authenticated, role/ownership/department-filtered real-time updates via **SSE** (`GET /api/v1/events/stream` with `Last-Event-ID` cursor replay) and **WebSocket** (`WS /api/v1/ws/events`), sliding-window `RateLimitMiddleware`, HS256 JWT `SignedTokenAuthVerifier`, optional PII-scrubbed `LangfuseCompatibleTracer`, background worker (`python -m app.worker`), operational diagnostics (`GET /api/v1/ops/status`), Docker/Compose definitions, and [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).
  - **Next.js Officer Command & Citizen Tracking Portal (`frontend/`):** Responsive TypeScript + Tailwind App Router UI with role-protected `/dashboard`, `/dashboard/complaints`, `/dashboard/complaints/[complaintId]`, `/dashboard/incidents`, `/dashboard/supervisor`, `/track`, `/track/[complaintId]`, `/track/preferences`, live SSE alerts, and notification drawer.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for schema, policy rules, hosting assessment, and dependency boundaries.

## Windows PowerShell Setup & Commands

Start from the repository root (`HackFusion`), copy `.env.example` to `.env`, and work inside `backend`:

```powershell
Copy-Item .env.example .env
Set-Location backend
```

1. **Create & activate virtual environment:**

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

2. **Install dependencies:**

   ```powershell
   python -m pip install -r requirements-dev.txt
   ```

   > **Windows Application Control fallback:** If copied `.venv\Scripts\python.exe` stubs are blocked by Windows Application Control (`WinError 4551`), install into `.venv\site-packages` and set `PYTHONPATH`:
   >
   > ```powershell
   > python -m pip install --target .venv\site-packages -r requirements-dev.txt
   > $env:PYTHONPATH = "$PWD\.venv\site-packages;$PWD"
   > ```

3. **Configure `.env` and apply Alembic migrations (`0001` through `0006`):**

   Set `PERSISTENCE_BACKEND=postgres` and `DATABASE_URL=postgresql+asyncpg://...` in `.env` (plus optional `AUTH_*`, `POLICY_*`, `MASTER_DATA_*`, `AI_PROVIDER=mock`, `EMBEDDING_PROVIDER=mock`, `HISTORICAL_*`/`DUPLICATE_*`, `PREDICTION_*`/`SLA_RISK_*`, `WHATSAPP_*`, `NOTIFICATIONS_*`, `RATE_LIMIT_*`, and `LANGFUSE_*` settings documented in `.env.example`), then run:

   ```powershell
   python -m alembic upgrade head
   ```

4. **Run the FastAPI backend:**

   ```powershell
   python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
   ```

5. **Run Telegram polling (optional standalone CLI with bot token configured):**

   ```powershell
   python -m app.channels.telegram.polling
   ```

6. **Run the Next.js Officer & Citizen Web Portal:**

   ```powershell
   Set-Location ../frontend
   npm install
   npm run dev
   ```

7. **Run backend background worker (optional alongside FastAPI API):**

   ```powershell
   Set-Location ../backend
   python -m app.worker
   ```

8. **Run automated tests, formatting, lint, and strict type checks:**

   ```powershell
   # Backend (inside backend/)
   python -m pytest -v
   python -m ruff format --check app tests alembic ../scripts
   python -m ruff check app tests alembic ../scripts
   python -m mypy

   # Frontend (inside frontend/)
   npm run lint
   npm run typecheck
   npm run build
   ```

## Known Dataset & Deployment Notes (Phase 8)

- **Deterministic Mock Providers & Experimental Synthetic SLA Model:** Local development and tests run credential-free via `AI_PROVIDER=mock`, `EMBEDDING_PROVIDER=mock`, and `WHATSAPP_PROVIDER=mock`; Phase 7 SLA artifact `sla-model-1.0.0` remains explicitly marked **`is_experimental=true`** (`dataset_origin=synthetic`) until retrained on real institutional resolution logs.
- **Official Category/Department CSVs Absent From Repo:** Neither `grievance_category_master.csv` nor `department_directory.csv` is included yet, so `grievance_categories` and `departments` start empty until uploaded via `POST /api/v1/admin/master-data/import`.
- **External Integrations & Future Extensions:** Live Meta WhatsApp Cloud API delivery, Telegram Cloud webhook/polling, external Langfuse Cloud ingestion, and production hosting require operator-supplied credentials verified against staging targets (see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)). Voice/audio intake remains a dedicated future extension.
