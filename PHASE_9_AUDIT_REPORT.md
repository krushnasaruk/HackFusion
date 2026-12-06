# HackFusion — Phase 9 Stage A Repository & Security Audit Report

**Audit Date:** 2026-12-04  
**Repository:** `c:\projects for github\HackFusion`  
**Branch / Commit:** `main` (`0418d58 Initial commit` + uncommitted Phases 1–8 working tree)  
**Scope:** Complete source-level security, architecture, integration, test, and deployment audit across Phases 1–8 prior to any Stage B–G remediation.

---

## 1. Environment & Repository Snapshot

- **Git & Cleanliness:** `.gitignore` ignores `.env` / `.env.*` while preserving `.env.example` (lines 31–34). No `.env` file currently exists in the repository root or `backend/`. Git history scan confirmed zero matches for real bot credentials (`CLEAN_GIT_HISTORY`).
- **Docker / Tunnel Tooling Availability:**
  - `docker`: **not installed / unavailable** (`docker not found`)
  - `docker compose`: **not installed / unavailable** (`docker compose not found`)
  - `cloudflared` / `ngrok`: **neither installed** (`winget` is installed on Windows for optional approved installation)
  - **PostgreSQL Client Tools (via `pgserver`):** `pg_dump.exe`, `pg_restore.exe`, and `psql.exe` are present under `backend/.venv/site-packages/pgserver/pginstall/bin/`.
- **Active Processes:** No local `uvicorn`, `python -m app.worker`, `python -m app.channels.telegram.polling`, or Next.js server processes are currently running.

---

## 2. Verified Architectural Invariants (Phases 1–8)

| Domain / Invariant | Verification Result | Source Evidence |
| :--- | :--- | :--- |
| Canonical ID Format (`HF-YYYY-XXXXXXXX`) | **Verified** | `backend/app/models/ids.py:16-68`, `models/complaint.py:127-132`, `models/audit.py:41-48` |
| Single Canonical `ComplaintService` & DB Confirmation Gate | **Verified** | `app/services/complaint_service.py:202-206`, `app/channels/intake_service.py:120`, `app/database/tables.py:93` (`confirmed_by_submitter IS TRUE`) |
| Append-Only Audit & Policy DB Immutability (`UPDATE`/`DELETE`) | **Verified** (except missing `TRUNCATE` trigger) | `alembic/versions/0001_initial_schema.py:231-251`, `0002_phase4_master_data_and_policy.py:333-353`, `ai_system_invariants` check constraint |
| Parameterized SQL Queries | **Verified** | Zero string-interpolated raw SQL in `app/` or `alembic/`; all repository queries use SQLAlchemy Core with bound parameters |
| Fail-Closed Auth & HS256 JWT Signature Verification | **Verified** | `app/infrastructure/auth.py:14-70`, `app/core/security.py:63-72, 194-270` (`alg == "HS256"`, `hmac.compare_digest` before claims read) |
| Deterministic Policy Authority Over AI (`never_auto_reject`, fail-closed DB) | **Verified** (subject to subcategory bug below) | `app/policy/engine.py:59-211`, `app/policy/models.py:166-184`, `postgres_policy_repository.py:99-125` |
| Finite AI Triage Graph & Injection Regex Screening | **Verified** | `app/ai/orchestration/graph.py:21-73`, `app/ai/models.py:18-22`, `app/ai/orchestration/nodes.py:517-585` |
| Non-Destructive Duplicate Detection & Incident Preservation | **Verified** | `app/historical/services/duplicate_detection_service.py:332-415`, `app/historical/services/incident_service.py:84-170` |
| Experimental Predictive SLA Boundaries & Non-PII Features | **Verified** | `app/models/prediction.py:184-287, 326-330`, `app/prediction/features/extractor.py:61-100`, `manifest.json` (`is_experimental=true`) |
| Staff Internal Notes Tagged `staff_only` | **Verified** | `app/services/complaint_workflow_service.py:674-678, 1139-1143, 1232` |
| Citizen Resolution Dispute Reopening & Audit Retention | **Verified** | `app/services/complaint_workflow_service.py:1012-1112` |
| WhatsApp & Telegram Webhook Constant-Time Secret Checks | **Verified** | `app/channels/whatsapp/router.py:34-97`, `app/channels/telegram/router.py:66-80` |
| Frontend XSS Hygiene & `.env.example` Placeholders | **Verified** | Zero `dangerouslySetInnerHTML`, `innerHTML`, `eval(`, `localStorage`, or `document.cookie` in `frontend/src/**`; `.env.example:1-145` has placeholders only |

---

## 3. Concrete Security Vulnerabilities Found (Severity-Ranked)

### Critical
1. **Unverified Citizen Authentication / Session Takeover (`app/api/v1/auth.py:119-161`, `app/services/complaint_service.py:243`)**
   - `POST /api/v1/auth/citizen/session` mints a full `Role.STUDENT` JWT (`complaints:read`, `complaints:respond`, `notifications:read`) from only `(complaint_id, originating_channel, channel_user_ref)`, while `channel_identity_verified` defaults to `False`. No single-use challenge, OTP, channel delivery proof, attempt limit, or replay protection exists — effectively treating a complaint ID and public channel handle as credentials.
2. **Subcategory Policy Bypass Silences `sensitive` & `identity_hiding_required` (`app/services/complaint_service.py:127-149, 287-300`, `app/infrastructure/postgres_master_data_repository.py:227-230`)**
   - When an institutional category has >= 2 active subcategories and no row with `subcategory_code IS NULL`, `ComplaintService.resolve_category` picks `rows[0]`, **but** `create_complaint` invokes `PolicyService.evaluate(..., category_code=..., subcategory_code=None)`. `get_grievance_category(..., subcategory_code=None)` returns `None`, causing `DeterministicPolicyEngine` to record `sensitive=False` and `identity_hiding_required=False` on sensitive subcategory complaints.

### High
3. **Rate Limit Bypass via Unvalidated `X-Forwarded-For` Spoofing (`app/core/rate_limit.py:47-55`)**
   - `RateLimitMiddleware` unconditionally uses `X-Forwarded-For` from untrusted callers, allowing any client to rotate spoofed headers to bypass auth and general rate limits. Additionally, only `/health` is exempt (omitting `/api/v1/health` and `/api/v1/health/ready`).
4. **Sensitive Historical Record Partial Redaction Leak (`app/schemas/historical.py:130-155`, `app/historical/services/retrieval_service.py:226-256, 389-484`)**
   - `HistoricalCaseResponse.from_record` masks `description` on sensitive cases but exposes raw `summary`, `locality`, `landmark`, and `resolution_summary`. `HistoricalRetrievalService.retrieve_evidence` masks `locality`/`landmark` only when **both** `rec.is_sensitive` and `sensitive_mode` are true and leaves `summary`/`resolution_summary` unredacted. `compare_with_case` performs zero sensitivity redaction and zero caller department check.
5. **Cross-Department & Cross-Channel RBAC Gaps Across Shared APIs & Realtime Streams**
   - `app/api/v1/complaints.py:45, 64-68, 91-95, 105-172` and `app/api/v1/incidents.py`, `prediction.py`, `prioritization_service.py` either omit `actor.channel` validation for students or omit `actor.department_code` scoping for `Role.OFFICER` / `Role.SUPERVISOR`.
   - `ComplaintWorkflowService._enforce_staff_department_scope` (`complaint_workflow_service.py:159-162`) ignores `actor.department_code` when `actor.role == Role.SUPERVISOR`, failing to isolate department-scoped supervisors.
   - `ComplaintWorkflowService.get_dashboard_summary` (`:227-249`) returns global KPIs across all departments to department-scoped officers.
   - `complaint.created`, `notification.updated`, and `incident.updated` publish events with `department_code=None` (`realtime/broker.py:30-36`), broadcasting events across departments.
6. **Mandatory Human-Review Guard Bypass & `CLOSED` Mutation Gap (`app/services/complaint_workflow_service.py:591-600, 856-961`)**
   - `citizen_confirm_resolution` checks `is_sensitive` but ignores `requires_human_review`, allowing citizen confirmation to auto-transition `requires_human_review=True` non-sensitive cases directly to `RESOLVED`. Non-reopen status changes also do not block mutating already `CLOSED` cases.
7. **Missing HTTP Security Headers & `WWW-Authenticate` (`app/main.py`, `app/core/middleware.py`, `app/api/error_handlers.py`, `frontend/next.config.ts`)**
   - No `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, `Content-Security-Policy`, `Cache-Control: no-store` (on auth/API responses), `Strict-Transport-Security`, or `WWW-Authenticate: Bearer` on 401 responses.
8. **JWT Exposed in URL Query String & Missing WebSocket `Origin` Validation (`app/api/v1/realtime.py:61, 115-140`, `frontend/src/lib/auth.tsx:89-94`)**
   - SSE/WS endpoints accept bearer tokens via `?token=`, exposing JWTs in URLs/logs, and `WS /api/v1/ws/events` performs no `Origin` header check against `CORS_ALLOWED_ORIGINS`.

### Medium / Low
9. **Staff Detail Policy Decision Reporter ID Leakage (`app/schemas/phase8.py:279-281`)**: `StaffComplaintDetailResponse.from_detail` does not call `apply_identity_hiding_policy` or mask `requested_by_actor_id` when `identity_hiding_required=True`.
10. **Unsigned Local Model Manifest + `joblib.load` (`app/prediction/training/registry.py:67-86`)**: Model checksum is stored inside sibling `manifest.json` without signature or pinned config digest.
11. **WhatsApp Replay Window & Missing Message ID Dedupe Bypass (`app/channels/whatsapp/handlers.py:157-160`)**: Empty `msg.get("id")` falls back to `uuid4().hex`, bypassing `webhook_events` deduplication; timestamps lack a replay freshness cutoff.
12. **Cross-Channel Notification IDOR on Shared Numeric User IDs (`postgres_phase8_repository.py:507, 546`, `api/v1/notifications.py:24-27`)**: Notification retrieval/mark-read matches only `recipient_user_ref` without channel scoping.
13. **CSV Formula Injection, Mapping Dry-Run Gap & LIKE Wildcard Unescaping (`csv_importer.py`, `master_data_service.py:332-405`, `postgres_repositories.py:522-529`)**: Formula prefixes (`=`, `+`, `-`, `@`) are unvalidated; `/validate` skips DB mapping conflict checks; `.ilike` lacks wildcard escaping.
14. **Secret/Log Scrubbing, JWT Claims & Trigger Hardening (`security.py:21-46, 194-270`, `logging.py:18-24, 79`, `postgres_repositories.py:46-53`)**: Exact-key-only redaction, unescaped `Postgres` DSN/Bearer JWT log patterns, `logger.propagate = True`, `InMemoryAuditSink` lacks sanitization, missing `BEFORE TRUNCATE` triggers on `audit_logs`/`policy_decisions`, and double-prefixed check constraint names in `0004`.

---

## 4. Concrete Functional & Integration Defects

1. **Telegram Webhook Outbound Reply Unwired (`app/api/container.py:439-442`, `app/channels/telegram/adapter.py:170`)**: `telegram_adapter` in FastAPI container has `reply_sender=None`; `PTBBotReplySender` is only initialized for polling, so webhook calls do not send replies to Telegram.
2. **Telegram Outbound Notification Dispatcher Unwired (`app/api/container.py:279`)**: `TelegramNotificationSender()` is built with `dispatcher=None`, skipping all async Telegram status/escalation alerts.
3. **Telegram `/status` KeyError on Phase 8 States (`app/channels/telegram/messages.py:38-57`)**: `STATUS_LABELS` omits `CLARIFICATION_REQUESTED`, `RESOLUTION_PROPOSED`, and `REOPENED`.
4. **Missing Telegram `/language` Command & Webhook Error Poisoning (`app/channels/telegram/handlers.py:270-382`, `router.py:88-116`)**: `/language` is unsupported (falls back to `/help`); webhook claim stays `RECEIVED` if `process_raw_payload` throws; `handlers.py:1150` bypasses `UnifiedChannelIntakeService` allowing staff RAG calls during Telegram `/triage`. Also `category_keyboard` (`cat:{code}`) can exceed Telegram's 64-byte `callback_data` cap if `len(code) > 60`.
5. **WhatsApp Short `/triage` Input Crash (`app/channels/whatsapp/handlers.py:936, 987`)**: Uncaught `ValidationAppError` turns expected user input validation errors into `failed_events += 1`.
6. **Frontend Runtime Crash & Schema Mismatches (`frontend/src/lib/types.ts:218-276`, `dashboard/complaints/[complaintId]/page.tsx:294-305`, `dashboard/supervisor/page.tsx:73-82`)**:
   - Frontend reads `hit.case.historical_case_id` / `hit.case.summary`, whereas backend returns flat `HistoricalSearchHit` items (throws `TypeError` at runtime whenever RAG hits > 0).
   - `DepartmentAnalyticsItem` and `TrendItem` field names do not match backend DTOs, rendering blank supervisor tables.
   - `supervisor/page.tsx` mutations lack `try/catch`.
7. **Split-Process Worker Heartbeat & Sync Retry Exhaustion (`worker.py:28`, `ops.py:48`, `notifications/service.py:192-236`)**:
   - Worker heartbeat lives only in process memory inside `worker` container (`ops/status` in `backend` never sees it).
   - `UnifiedNotificationService` exhausts `max_attempts` in a tight synchronous loop on initial send failure, preventing background `worker.py` retry sweeps from picking up transient failures.
   - `officer-queue` / `supervisor-queue` notifications cannot be queried via `GET /api/v1/notifications`.
8. **Duplicate Indexing Sync Truncated at 100 & Pool Lock Duration (`duplicate_detection_service.py:263-264`, `handlers.py:145`)**: Only first 100 complaints are indexed per check; `user_lock` holds DB transaction locks across slow external LLM HTTP calls; `realtime_broker.publish` runs inside `create_complaint` prior to enclosing lock commit.

---

## 5. Missing External Integrations & Deployment Blockers

| Component / External Service | Current Status | Blocking Detail |
| :--- | :--- | :--- |
| PostgreSQL 16 + `pgvector` | Locally verified (`pgserver`) | Live backup/restore rehearsal (`pg_dump`/`pg_restore`) not yet executed |
| Telegram Bot API | Integration bugs in code | Bot token not configured in `.env`; webhook `reply_sender` & `TelegramNotificationSender` unwired; no public HTTPS tunnel/domain |
| Meta WhatsApp Cloud API | Mocked transport verified only | Meta WABA credentials, approved templates, & staging webhook unconfigured |
| External LLM & Embedding Providers | Mocked only (`factory.py:54-87` fail closed) | HTTP provider clients for external `openai_compatible` endpoints not configured/validated against live APIs |
| Langfuse Cloud Export | Local tracer verified only | External host/keys unset (`LANGFUSE_ENABLED=false`) |
| Docker Containers & Compose | `docker` unavailable locally; static config defects | Both `Dockerfile`s run as `root` with no `HEALTHCHECK`; `docker-compose.yml` lacks persistent `pgdata` volume, bakes localhost URL at frontend build time, and omits worker shared DB telemetry |
| Automated Frontend Tests | **0 tests** | Only `eslint` + `tsc` + `next build` exist; runtime schema mismatches slipped past static checks |

---

## 6. Test Gaps Summary

- Zero tests for channel-bound single-use citizen challenge/OTP verification, expiry, brute-force attempt limit, replay rejection, and fail-closed Web verification.
- Zero tests for `category_code` subcategory-only policy inheritance (`sensitive=True` propagation).
- Zero tests for `X-Forwarded-For` rate-limit spoofing bypass, HTTP security headers, WebSocket `Origin` enforcement, or SSE query-token elimination.
- Zero tests for department-scoped `Role.SUPERVISOR` isolation, `complaints.py`/`incidents.py`/`prediction.py` cross-department `Role.OFFICER` rejection, sensitive historical case field redaction with `sensitive_mode=False`, or `requires_human_review=True` human sign-off preservation across `citizen_confirm_resolution`.
- Zero tests for Telegram `/status` on Phase 8 states, `/language` command, webhook claim failure retry recovery, `notification` worker retry pickup, or Frontend schema contract tests.
