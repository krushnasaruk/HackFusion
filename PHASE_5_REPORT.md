# HackFusion — Phase 5 Report: Conversational Intelligence & Controlled AI Triage

## 1. Phase Objective

Implement Phase 5 only: introduce HackFusion's first controlled conversational AI grievance
understanding and triage subsystem using **LangGraph** state-graph orchestration and a
vendor-neutral `AIModelProvider` boundary, operating strictly under:

**AI recommends -> Deterministic `PolicyService` evaluates -> Authorized Backend Service executes**

No Phase 6+ features (WhatsApp Cloud API, `pgvector` embeddings/RAG, duplicate clustering,
XGBoost/SLA models, remote Langfuse cloud export, live external webhooks, voice intake, or frontend
UI) were implemented.

---

## 2. Architecture & Dependency Boundaries (`backend/app/ai/`)

- **`AIModelProvider` (`backend/app/ai/providers/`)**:
  - Vendor-neutral async `AIModelProvider` protocol enforcing structured output extraction and
    classification against strict Pydantic models (`StructuredGrievanceExtraction`,
    `CategoryClassificationSuggestion`), with normalized failures (`AIProviderUnavailableError`,
    `AIProviderTimeoutError`, `AIProviderInvalidOutputError`).
  - `validate_safe_model_text` rejects HTML `<script>` sequences, `javascript:`, embedded URLs
    (`http://`/`https://`), SQL statements, and shell substitutions inside untrusted model output.
  - `MockAIModelProvider` (`backend/app/ai/providers/mock.py`) executes deterministic,
    credential-free inference for English (`en`), Hindi (`hi`), and Marathi (`mr`), including
    location/duration/urgency/sensitive keyword extraction and configurable failure injections
    (`unavailable`, `timeout`, `invalid_json`, `invalid_schema`, `missing_confidence`,
    `prompt_injection`).
  - `build_ai_provider` (`backend/app/ai/providers/factory.py`) fails closed with
    `UnavailableAIProvider` when `ai_triage_enabled=False`, `ai_provider="disabled"`, or
    `ai_provider="openai_compatible"` without credentials/base URL.
- **Versioned Prompt Templates (`backend/app/ai/prompts/`)**:
  - `grievance_extraction.py`, `category_classification.py`, and `clarification.py`
    (`PROMPT_BUNDLE_VERSION = "2026.1.0"`).
  - Prompt instructions and raw prompt templates are kept strictly internal and excluded from HTTP
    responses, Telegram messages, and `audit_logs`.
  - Multilingual EN/HI/MR clarification templates ask a single non-intrusive question at a time.
- **LangGraph Orchestration (`backend/app/ai/orchestration/`)**:
  - Compiled `StateGraph` (`build_triage_graph` in `graph.py`) pinned to
    `langgraph>=1.2.0,<2.0.0`:
    1. `detect_language`
    2. `extract_grievance` (bounded by `ai_request_timeout_seconds` & `ai_max_retries`) ->
       `fallback_end` on exhausted failure
    3. `classify_category` (candidate list constrained strictly to active master data)
    4. `validate_and_check_missing` -> `clarification -> END` (when clarification is needed and
       `clarification_count < ai_max_clarifications`, skipping already-asked fields) or
       `evaluate_policy`
    5. `evaluate_policy` (calls authoritative Phase 4 `PolicyService.evaluate(...)` as
       `ActorType.AI_SYSTEM`) -> `policy_failed_end` (fail closed if unavailable) or
       `human_review_check -> END`
  - Model nodes perform zero direct database writes and zero direct Telegram sends.
- **Controlled Orchestration Service (`backend/app/ai/services/ai_triage_service.py`)**:
  - Coordinates active master-data/legacy category lookup, LangGraph execution, mandatory
    `PolicyService` invocation, `StructuredLocalTracer` spans, and immutable `ActorType.AI_SYSTEM`
    (`component_id="ai_triage_service"`) audit persistence.

---

## 3. Master Data & Deterministic Policy Authority

- Classification is strictly constrained to active institutional master-data categories (or the
  temporary Phase 2 fallback catalogue prior to CSV import). Any unknown/invented or inactive
  `category_code` returned by a model provider is discarded (`validated_against_master_data=False`,
  `category_code=None`) and forces human review via `PolicyService`.
- Low or missing confidence (`confidence < policy_confidence_threshold` or
  `ConfidenceSource.MISSING`) forces mandatory human review through `DeterministicPolicyEngine`.
- Sensitive grievances (e.g., harassment/ragging) deterministically enforce
  `sensitive=True`, `requires_human_review=True`, `identity_hiding_required=True`,
  `identity_protection_applied=True`, and `auto_resolution_allowed=False`.
- When `PolicyService` is unavailable (`ServiceUnavailableError`), `AITriageService` records a
  fail-closed `AI_SYSTEM` audit entry and re-raises `ServiceUnavailableError` (HTTP `503`), never
  forging approvals or auto-submitting complaints.

---

## 4. Database Schema, Telegram `/triage`, Review Card & API Integration

- **Additive Alembic Migration (`0003_phase5_clarification_state.py`)**:
  - Extends `conversation_sessions.valid_state` check constraint additively to allow `'clarification'`
    while preserving existing complaints, sessions, master data, and audit logs.
  - `ConversationSession` (`backend/app/channels/telegram/conversation.py`) adds AI draft fields
    (`intake_mode`, `original_message`, `ai_summary`, `ai_decision_id`,
    `ai_requires_human_review`, `ai_identity_hiding`, `missing_fields`,
    `pending_clarification_field`, `clarification_count`, `reported_duration`) cleared cleanly
    on cancellation, expiry, or completion.
- **Telegram Bot Flows (`backend/app/channels/telegram/`)**:
  - **Backward Compatibility Preserved:** `/start` continues the exact Phase 2–4 manual guided
    flow (`LANGUAGE_SELECTION -> DESCRIPTION -> CATEGORY -> LOCATION -> URGENCY -> CONFIRMATION`).
  - **AI Intake (`/triage` & `/triage <text>`):** Registered in `register_ptb_handlers` and
    handled in `TelegramUpdateHandler` with single-question `CLARIFICATION` loops, safe fallback
    to manual `CATEGORY` (preserving typed text), and AI-enriched EN/HI/MR HTML-escaped review cards
    displaying original message, AI summary, suggested category, extracted location, urgency,
    missing info, and mandatory human-review/privacy notices with Confirm / Edit / Cancel buttons.
  - Confirming calls `ComplaintService.create_complaint(..., ai_decision_id=..., original_message=...)`
    recording canonical `HF-YYYY-XXXXXXXX` IDs and correlating `ai_decision_id` inside `audit_logs`.
- **HTTP Endpoint (`backend/app/api/v1/ai.py`, `backend/app/schemas/ai.py`)**:
  - `POST /api/v1/ai/triage` protected by `require_roles(Role.STUDENT, Role.OFFICER, Role.SUPERVISOR, Role.ADMIN, Role.AI_SYSTEM)`.
  - Always returns `complaint_created: false` and sanitized DTOs (`AITriageResponse`,
    `AITriagePolicySummary`), never creating complaints automatically and failing closed (`503`)
    if `PolicyService` is unavailable.
- **Observability & Auditing (`backend/app/infrastructure/observability.py`)**:
  - `StructuredLocalTracer` records sanitized Langfuse-compatible trace events locally when
    `OBSERVABILITY_ENABLED=true`, with zero external network calls or cloud credentials.
  - Raw grievance prose, prompt templates, API keys, and unmasked confidential user IDs are
    excluded from both `audit_logs` and local telemetry.

---

## 5. Configuration & Documentation Updates

- `.env.example`: Added non-secret Phase 5 defaults (`AI_PROVIDER=mock`,
  `AI_MODEL=mock-grievance-model`, `AI_REQUEST_TIMEOUT_SECONDS=30.0`, `AI_MAX_RETRIES=2`,
  `AI_MAX_CLARIFICATIONS=2`, `AI_TRIAGE_ENABLED=true`, plus commented `AI_API_KEY` and
  `AI_BASE_URL` placeholders).
- `backend/app/core/config.py`: Added typed Pydantic validation rejecting embedded URL
  credentials, non-HTTP(S) schemes, non-finite timeouts, and invalid retry/clarification bounds.
- `docs/ARCHITECTURE.md` & `README.md`: Updated to reflect Phase 5 modules, LangGraph workflow,
  Telegram `/triage`, `POST /api/v1/ai/triage`, and deferred Phase 6+ scope.

---

## 6. Files Added and Modified

- **Added:**
  - `backend/alembic/versions/0003_phase5_clarification_state.py`
  - `backend/app/ai/__init__.py`
  - `backend/app/ai/models.py`
  - `backend/app/ai/orchestration/__init__.py`
  - `backend/app/ai/orchestration/edges.py`
  - `backend/app/ai/orchestration/graph.py`
  - `backend/app/ai/orchestration/nodes.py`
  - `backend/app/ai/orchestration/state.py`
  - `backend/app/ai/prompts/__init__.py`
  - `backend/app/ai/prompts/category_classification.py`
  - `backend/app/ai/prompts/clarification.py`
  - `backend/app/ai/prompts/grievance_extraction.py`
  - `backend/app/ai/providers/__init__.py`
  - `backend/app/ai/providers/base.py`
  - `backend/app/ai/providers/factory.py`
  - `backend/app/ai/providers/mock.py`
  - `backend/app/ai/services/__init__.py`
  - `backend/app/ai/services/ai_triage_service.py`
  - `backend/app/api/v1/ai.py`
  - `backend/app/schemas/ai.py`
  - `backend/tests/unit/test_ai_providers_and_extraction.py`
  - `backend/tests/unit/test_ai_orchestration_and_policy.py`
  - `backend/tests/integration/test_phase5_ai_triage_api_and_telegram.py`
  - `PHASE_5_REPORT.md`
- **Modified:**
  - `.env.example`
  - `README.md`
  - `docs/ARCHITECTURE.md`
  - `backend/requirements.txt`
  - `backend/pyproject.toml`
  - `backend/app/core/config.py`
  - `backend/app/infrastructure/observability.py`
  - `backend/app/channels/telegram/conversation.py`
  - `backend/app/channels/telegram/messages.py`
  - `backend/app/channels/telegram/router.py`
  - `backend/app/channels/telegram/handlers.py`
  - `backend/app/schemas/complaint.py`
  - `backend/app/services/complaint_service.py`
  - `backend/app/api/v1/router.py`
  - `backend/app/api/container.py`
  - `backend/app/api/dependencies.py`
  - `backend/tests/conftest.py`
  - `backend/tests/integration/test_telegram_flow.py`

---

## 7. Verification Classification (Implemented & Tested vs Mocked vs Deferred)

| Capability | Status | Details |
| :--- | :--- | :--- |
| LangGraph triage DAG (`StateGraph`), bounded retries, clarification loop limit, prompt injection rejection | **Implemented & Tested** | Verified in `test_ai_providers_and_extraction.py` and `test_ai_orchestration_and_policy.py` |
| Master-data classification constraint, low/missing confidence human review, sensitive identity hiding, policy outage fail-closed `503` | **Implemented & Tested Live (Local PostgreSQL)** | Verified with `PolicyService` + `pgserver` in unit tests and `test_phase5_ai_triage_api_and_telegram.py` |
| Telegram `/triage` EN/HI/MR intake, `CLARIFICATION` DB persistence, AI review card, Edit/Cancel/Confirm idempotency, manual fallback | **Implemented & Tested Live (Local PostgreSQL)** | Verified across Scenarios 1–4 + Hindi flow + DB state inspection in `test_phase5_ai_triage_api_and_telegram.py` |
| `POST /api/v1/ai/triage` RBAC, zero auto-complaint creation, `AI_SYSTEM` audit correlation (`audit_logs`) | **Implemented & Tested Live (Local PostgreSQL)** | Verified with synthetic CSV master data and PostgreSQL audit verification |
| FastAPI server startup & liveness/readiness probes (`/health`, `/api/v1/health/ready`) | **Implemented & Tested Live** | Live `uvicorn app.main:app` process probed at `200 OK` |
| LLM Inference Provider (`AIModelProvider`) | **Mocked Deterministically (Credential-Free)** | `MockAIModelProvider` active by default (`AI_PROVIDER=mock`); remote `openai_compatible` transport intentionally disabled / fails closed cleanly in Phase 5 |
| HTTP `AuthVerifier` & Telegram network transport | **Mocked / Test Substitutes** | `StubAuthVerifier` for API test tokens; `IncomingTelegramEvent`/`OutgoingTelegramAction` handler invocation without Telegram cloud polling |
| Langfuse Cloud telemetry, `pgvector` RAG, duplicate detection, XGBoost SLA prediction, WhatsApp, voice, Web UI | **Deferred to Phase 6+** | Only `StructuredLocalTracer` (local sanitized span logging) implemented in Phase 5 |

---

## 8. Commands Executed, Quality Gates & Test Results

Executed from `backend/` (`Python 3.11.18`, `PYTHONPATH=.venv\site-packages;.`) after all final code, configuration, and documentation edits:

1. **Ruff format check (`python -m ruff format --check app tests alembic`)**:
   - **Result:** Exit `0` — `128 files already formatted`.
2. **Ruff lint (`python -m ruff check app tests alembic`)**:
   - **Result:** Exit `0` — `All checks passed!`.
3. **Strict MyPy (`python -m mypy`)**:
   - **Result:** Exit `0` — `Success: no issues found in 128 source files`.
4. **Full Pytest Suite (`python -m pytest -v`)**:
   - **Result:** **`131 passed in 41.68s`** (`0` failed, `0` skipped, `0` warnings).
   - Includes all Phase 1–4 regressions (`115` tests) plus `16` new Phase 5 tests:
     - `tests/unit/test_ai_providers_and_extraction.py` (`5 passed`): AI settings/URL bounds, factory fail-closed behavior, EN/HI/MR detection + clarification templates, EN/MR/incomplete/sensitive extraction without fabrication, script/URL/SQL rejection, and provider failure modes.
     - `tests/unit/test_ai_orchestration_and_policy.py` (`9 passed`): transient retry recovery, exhausted fallback to manual, disabled mode audit, invented category rejection, low/missing confidence human review, sensitive harassment identity hiding & sanitized logs/traces, policy outage fail-closed `ServiceUnavailableError`, max clarification loop termination, and secret redaction.
     - `tests/integration/test_phase5_ai_triage_api_and_telegram.py` (`2 passed`): `POST /api/v1/ai/triage` RBAC (`401`/`422`/`503`/disabled/`200`) + zero auto-submission + `AI_SYSTEM` PostgreSQL audits; and end-to-end Telegram Demo Scenarios 1–4 + Hindi `/triage` + `CLARIFICATION` PostgreSQL constraint check + Edit/Cancel/Idempotent Confirm + corrupted-provider manual fallback.
5. **Live FastAPI Startup Probe (`uvicorn app.main:app` on port `18765`)**:
   - `GET /health` -> `200 {"status":"ok","service":"HackFusion Grievance Redressal API","version":"0.1.0","environment":"development"}`.
   - `GET /api/v1/health/ready` -> `200 {"status":"ok","checks":{"database":{"status":"ok"}},...}`.
6. **Secret & Working Tree Hygiene Check**:
   - `git status --short` and regex secret scan across `.env.example`, `backend/app/**/*.py`, and `backend/tests/**/*.py` confirmed zero leaked API keys or credentials.

---

## 9. Scope Compliance Confirmation

Confirmed: **Phase 5 only** has been implemented, verified, and documented. Phase 5 stops cleanly
here awaiting explicit human approval before proceeding to Phase 6.
