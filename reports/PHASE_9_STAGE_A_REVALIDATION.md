# Phase 9 — Stage A: Repository Revalidation Report

**Audit Date:** 2026-12-06  
**Repository:** `c:\projects for github\HackFusion` (`main` @ `0418d58`, uncommitted Phase 1–9 working tree)  
**Scope:** Independent source-level revalidation of the actual repository state prior to final Stage B–G remediation and validation. Previous reports (`PHASE_9_REPORT.md`, `INTEGRATION_STATUS.md`) were not accepted at face value.

---

## 1. Environment & Toolchain Baseline

- **Git & Secrets Hygiene:** `.env` is ignored via `.gitignore` and exists locally in `backend/.env` (untracked, zero credentials exposed or inspected in source). `.env.example` contains placeholders only.
- **Database Schema:** Alembic migrations `0001_initial_schema.py` through `0007_phase9_security_hardening.py` are present; PostgreSQL 16 + `pgserver` (`pg_dump.exe`, `pg_restore.exe`, `psql.exe`) available inside `backend/.venv/site-packages/pgserver/`.
- **Host Container & Tunnel Tooling:** `docker`, `docker compose`, `cloudflared`, and `ngrok` are **not installed** on this Windows host.
- **Baseline Frontend Static Gates (`2026-12-06`):** `npm run lint` (`eslint . --max-warnings=0`) and `npm run typecheck` (`tsc --noEmit`) passed (`exit 0`); **0 automated frontend tests exist**.

---

## 2. Revalidation Findings (Verified Current Repository State)

### 2.1 Stage B Revalidation (Partially Fixed Prior to This Run)

| Item | Status on Revalidation | Exact Evidence & Remaining Gap |
|---|---|---|
| **B1 — Citizen Authentication Challenge Flow** | **MOSTLY FIXED, 1 GAP** | [`auth.py:179-351`](file:///c:/projects%20for%20github/HackFusion/backend/app/api/v1/auth.py#L179-L351), [`security.py:343-358`](file:///c:/projects%20for%20github/HackFusion/backend/app/core/security.py#L343-L358) (`hmac.compare_digest`), [`0007_phase9_security_hardening.py`](file:///c:/projects%20for%20github/HackFusion/backend/alembic/versions/0007_phase9_security_hardening.py). **Remaining Gap:** Challenge issuance, failed verification, and session grant in `auth.py` do not write immutable records to `AuditSink` (`audit_logs`). |
| **B2 — Sensitive Subcategory Policy Inheritance** | **FIXED & TESTED** | [`complaint_service.py:144-229,305-390`](file:///c:/projects%20for%20github/HackFusion/backend/app/services/complaint_service.py#L144-L229), [`policy_service.py:36-190`](file:///c:/projects%20for%20github/HackFusion/backend/app/services/policy_service.py#L36-L190), [`engine.py:28-358`](file:///c:/projects%20for%20github/HackFusion/backend/app/policy/engine.py#L28-L358). Passed unit + live PostgreSQL tests in Stage B prior run. |

### 2.2 Stage C Security & Functional Revalidation (`C1–C14`)

Direct inspection proved that multiple high/medium security controls and functional defects claimed as resolved in earlier documentation remain partially implemented, untested, or actively defective:

| Area | Verified Gaps Requiring Remediation in Stage C |
|---|---|
| **C1 — Rate Limiting & Proxy Trust** | Implemented with `trusted_proxy_ips`; `X-Forwarded-For` parser takes leftmost IP cleanly for single-proxy deployments, but XFF parsing when upstream appends proxy hops warrants hardening + explicit unit coverage for multi-hop proxy lists and `/api/v1/health` exemption. |
| **C2 — Historical Intelligence Privacy** | Sensitivity redaction fixed in [`retrieval_service.py`](file:///c:/projects%20for%20github/HackFusion/backend/app/historical/services/retrieval_service.py), but [`api/v1/historical.py:121-189`](file:///c:/projects%20for%20github/HackFusion/backend/app/api/v1/historical.py#L121-L189) ignores `actor.department_code` on `/historical/cases`, `/historical/cases/{id}`, and `/historical/search`, and `compare_with_case` omits `case.department_code` + policy fallback department checks. |
| **C3 — RBAC & Tenant Isolation** | 1) `list_staff_complaints` & `get_dashboard_summary` filter strictly on `complaints.assigned_department_code`, hiding policy-routed (`assigned_department_code=NULL`) complaints.<br>2) [`api/v1/incidents.py`](file:///c:/projects%20for%20github/HackFusion/backend/app/api/v1/incidents.py#L100-L245) misses dept enforcement on `create_incident` (no initial complaint) and target incident dept check on `link`/`unlink`.<br>3) [`api/v1/prediction.py`](file:///c:/projects%20for%20github/HackFusion/backend/app/api/v1/prediction.py#L39-L164) leaks global SLA/department/trend/drift KPIs and unfiltered refresh recommendations across departments.<br>4) [`api/v1/ops.py`](file:///c:/projects%20for%20github/HackFusion/backend/app/api/v1/ops.py#L17-L57) exposes global ops telemetry to department-scoped supervisors.<br>5) [`api/v1/notifications.py:55-58`](file:///c:/projects%20for%20github/HackFusion/backend/app/api/v1/notifications.py#L55-L58) & `complaint_workflow_service.py` leave `"officer-queue"` / `"supervisor-queue"` unscoped by department.<br>6) [`realtime/broker.py`](file:///c:/projects%20for%20github/HackFusion/backend/app/realtime/broker.py#L20-L50) does not validate student `channel`. |
| **C4 — Human Review & Transitions** | `add_internal_note` and `escalate_complaint` allow mutating `ComplaintStatus.CLOSED` records; `change_status` lacks explicit state transition validation; non-sensitive `requires_human_review=True` path in `citizen_confirm_resolution` has no dedicated test. |
| **C5 — API & Transport Security** | `WS /api/v1/ws/events` ([`realtime.py:144-149`](file:///c:/projects%20for%20github/HackFusion/backend/app/api/v1/realtime.py#L144-L149)) bypasses origin validation when `Origin` header is omitted (`origin is None`); `Cache-Control: no-store` omits complaint/historical/incident/prediction routes; `StarletteHTTPException` 401 omits `WWW-Authenticate: Bearer`. |
| **C6 — Model Artifact Security** | SHA-256 checksum pinning verified & tested; preserved in Stage C verification. |
| **C7 — WhatsApp Webhook Security** | [`whatsapp_webhook_max_age_seconds`](file:///c:/projects%20for%20github/HackFusion/backend/app/core/config.py#L178) (`300s`) is configured in settings but **never enforced** in `whatsapp/router.py` or `whatsapp/handlers.py`; empty `msg.id` deterministic fallback lacks dedicated test coverage. |
| **C8 — Data-Import & Search** | `historical/csv_importer.py` lacks CSV formula injection protection; `master_data_service.py` dry-run misses primary mapping conflicts among newly imported rows; `LIKE` escaping (`postgres_repositories.py:534-541`) lacks dedicated tests. |
| **C9 — Audit, Logging & Migrations** | 1) **Zero `BEFORE TRUNCATE` triggers** exist on `audit_logs` or `policy_decisions`.<br>2) `0004` check constraints double-prefix `ck_<table>_ck_<table>_*`, and `tables.py` misses `valid_id_format` on `complaints`.<br>3) LLM prompt/output log exclusion lacks dedicated unit assertion. |
| **C10 — Telegram Defects** | 1) Mid-flow `/language` without args breaks interactive button step handling (`handlers.py:416-436`) and `/language <code>` skips `category_label` refresh.<br>2) `keyboards.py:48-61` does not validate Telegram's 64-byte `callback_data` cap (`category_code` up to 64 chars creates 68-byte callback).<br>3) `try_claim_event` (`on_conflict_do_nothing`) never allows retry/recovery of `FAILED` webhook events.<br>4) `telegram/router.py:59-86` parses JSON body before checking webhook secret & payload byte cap, and skips dedupe on non-int `update_id`. |
| **C11 — WhatsApp Input Handling** | Empty text/interactive payloads in AI mode (`DESCRIPTION`/`CLARIFICATION`) trigger uncaught `ValidationAppError(code="empty_triage_message")`; short `/triage` leaves `intake_mode="ai"` stuck; `CLARIFICATION` skips `validate_location`; `submit_confirmed_complaint` omits `ValidationAppError` recovery; unknown `/commands` and `/language` fall through as free text. |
| **C12 — Frontend & API Contracts** | 1) **Zero automated frontend tests.**<br>2) SSE `recentEvents` capped at `25`, freezing all `.length`-keyed auto-refreshes after 25 events.<br>3) DTO/UI gaps (`DriftReport.feature_reports`, `telemetry.worker_iterations`/`recent_failures`, `422` Pydantic detail parsing in `api.ts`, `sessionStorage.setItem` unguarded in `auth.tsx`, inline `allowedRoles` loop in `AppShell`, loading states & double-submit prevention). |
| **C13 — Worker & Notification Reliability** | 1) `retry_pending_notifications` lacks `max_inline_attempts=1`, backoff scheduling (`next_retry_at`), `FOR UPDATE SKIP LOCKED`, and overcounts failures.<br>2) `"officer-queue"` / `"supervisor-queue"` leak across departments.<br>3) Worker restarts reset `worker_iterations` to 1, fail to persist `"error"` heartbeats, and `/ops/status` ignores stale heartbeat age. |
| **C14 — Duplicate Detection & Transaction Consistency** | 1) `_sync_unindexed_complaints` caps at `offset=5000` with N+1 embedding checks; `_list_incidents_for_complaint` caps `list_incidents(limit=100)`.<br>2) **Critical architectural concurrency defect:** `PostgreSQLConversationStore.user_lock` calls `DatabaseManager.advisory_lock` which holds an **open PostgreSQL transaction** across slow external LLM `/triage` calls and makes `ComplaintService.create_complaint`'s `transaction()` degrade to a savepoint — causing `realtime_broker.publish` to fire **before transaction commit**. |

### 2.3 Stage D & Stage E Revalidation Gaps

- **LLM & Embedding Providers (`D4`):** [`ai/providers/factory.py:67-82`](file:///c:/projects%20for%20github/HackFusion/backend/app/ai/providers/factory.py#L67-L82) and [`embeddings/providers/factory.py:59-87`](file:///c:/projects%20for%20github/HackFusion/backend/app/embeddings/providers/factory.py#L59-L87) return unavailable stubs for `"openai_compatible"` instead of an HTTP client adapter with retries/timeouts.
- **Langfuse Flush (`D5`):** [`main.py`](file:///c:/projects%20for%20github/HackFusion/backend/app/main.py#L22-L50) does not flush spans from API processes (only `worker.py` flushes), and `flush_async()` drops queues on HTTP error.
- **Docker & Packaging (`E`):** `worker` service in `docker-compose.yml` inherits backend HTTP `:8000` healthcheck cleanly marking worker unhealthy; `backend/requirements.txt` omits WebSocket library (`uvicorn[standard]`/`websockets`); `frontend/Dockerfile` omits `next.config.ts`/`public` and bakes localhost build URL; `scripts/benchmark_phase9.py` hardcodes Windows `.venv\site-packages` path.

---

## 3. Conclusion

Stage A revalidation is complete. Several Stage B/C/D/E defects verified in code require concrete remediation before final readiness scoring. Advancing automatically to **Stage B**.
