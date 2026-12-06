# HackFusion — Phase 4 Report: Institutional Master Data & Safety/Policy Engine

## 1. Phase Objective

Implement Phase 4 only: establish HackFusion's institutional master-data persistence layer, CSV
validation and import pipeline, RBAC-protected lookup and policy APIs, immutable policy auditing,
and an LLM-independent **Deterministic Policy & Safety Engine** acting as the authoritative backend
gate for sensitive grievances, identity hiding, human review mandates, confidence thresholds, and
department routing.

---

## 2. Preliminary Phase 3 Lock Verification Findings

Inspection of `backend/app/database/engine.py`, `backend/app/infrastructure/postgres_repositories.py`,
`DatabaseManager`, `TransactionManager`, `PostgreSQLConversationStore.user_lock(...)`, and
`PHASE_3_REPORT.md` uncovered a real defect prior to starting Phase 4:

- **Defect Identified:** While `PHASE_3_REPORT.md` described `PostgreSQLConversationStore.user_lock`
  as using a "transaction-scoped `pg_advisory_lock`", `DatabaseManager.advisory_lock()` actually
  checked out a *separate* connection in `AUTOCOMMIT` isolation mode and executed session-level
  `pg_advisory_lock` / `pg_advisory_unlock` in `finally:`. If `pg_advisory_unlock` raised
  `asyncio.CancelledError` (a `BaseException`) or failed on a pooled connection, that pooled
  connection could be returned to `QueuePool` with a session-level PostgreSQL advisory lock still
  held; additionally, each lock acquisition consumed two pool connections instead of one.
- **Remediation Implemented (`backend/app/database/engine.py`):**
  1. Updated `DatabaseManager.transaction()` so nested calls inside an ambient session create
     PostgreSQL SAVEPOINTs (`ambient.begin_nested()`).
  2. Replaced session-level `pg_advisory_lock` in `DatabaseManager.advisory_lock()` with
     **transaction-scoped** `SELECT pg_advisory_xact_lock(:lock_key)` executed on the single
     enclosing transaction (`TransactionManager.transaction()`).
  3. Because PostgreSQL unconditionally releases transaction-scoped advisory locks upon commit,
     rollback, unhandled exception, `asyncio.CancelledError`, or disconnect, pooled connections
     never leak advisory locks.
- **Verification Evidence (`backend/tests/integration/test_postgres_locking.py`):**
  - Proved lock mutual exclusion while held via `pg_try_advisory_xact_lock`, zero remaining rows in
    `pg_locks WHERE locktype = 'advisory'`, and clean reuse of a `pool_size=1, max_overflow=0`
    connection pool after normal exit, `ValidationAppError` rollback, and `asyncio.CancelledError`.
  - Proved two independent `DatabaseManager` / `PostgreSQLConversationStore` instances (sharing no
    `asyncio.Lock`) serialize strictly in PostgreSQL and roll back uncommitted session edits cleanly.

---

## 3. Source Datasets Found or Missing

- **Repository Search Executed:** Scanned the entire repository for `*.csv` files,
  `grievance_category_master.csv`, and `department_directory.csv`.
- **Result:** **Neither dataset exists in the repository.**
- **Action Taken:**
  - Retained the existing Phase 2 5-category `TEMPORARY_CATEGORY_CATALOGUE` in `categories` as an
    explicitly temporary baseline so Phase 2 Telegram intake and Phase 3 tests remain operational.
  - Did **not** invent official institutional categories in migrations (`grievance_categories`,
    `departments`, and `category_department_mappings` start empty after migration `0002`).
  - Built the schema and CSV validation/import API so official institutional datasets can be
    validated and imported later without schema changes.
  - All automated Phase 4 tests used clearly labeled synthetic test CSV fixtures; **real
    institutional data integration is NOT complete** until authoritative CSVs are provided and
    imported.

---

## 4. Database Schema Additions

Extended `backend/app/database/tables.py` additively with five tables and strict PostgreSQL constraints:

1. **`grievance_categories`**:
   - `id` (UUID PK), `category_code` (`VARCHAR(64)`), `category_name`, nullable `subcategory_code` &
     `subcategory_name`, `description`, explicit boolean policy flags (`is_sensitive`,
     `requires_identity_hiding`, `requires_human_review`, `auto_resolution_allowed`),
     `default_sla_days` (`1..365`), `is_active`, `source_version`, `created_at`, `updated_at`.
   - Functional unique index `ix_grievance_categories_code_subcode_unique` over
     `(category_code, COALESCE(subcategory_code, ''))`.
   - DB check constraints `ck_grievance_categories_subcategory_pair_valid`,
     `ck_grievance_categories_valid_sla_days`, and `ck_grievance_categories_sensitive_safety`
     (`(NOT is_sensitive) OR (requires_human_review IS TRUE AND auto_resolution_allowed IS FALSE)`).
2. **`departments`**:
   - `id` (UUID PK), unique `department_code` (`uq_departments_department_code`), `department_name`,
     `description`, `jurisdiction`, optional `taluka`, `is_active`, JSONB `contact_channel_metadata`,
     non-operational `mock_webhook_endpoint`, `source_version`, `created_at`, `updated_at`.
   - Query indexes `ix_departments_jurisdiction_taluka` and `ix_departments_is_active`.
3. **`category_department_mappings`**:
   - `id` (UUID PK), `category_id` FK -> `grievance_categories.id` (`fk_cat_dept_map_category_id`,
     `ON DELETE RESTRICT`), `department_id` FK -> `departments.id` (`fk_cat_dept_map_department_id`,
     `ON DELETE RESTRICT`), `default_assignee`, `priority` (`>= 1`), `is_primary`, `is_active`,
     `source_version`, `created_at`, `updated_at`.
   - Partial unique indexes `ix_cat_dept_map_active_unique` on `(category_id, department_id)`
     where `is_active IS TRUE`, and `ix_cat_dept_map_single_primary` on `(category_id)` where
     `is_active IS TRUE AND is_primary IS TRUE`.
4. **`policy_versions`**:
   - `id` (UUID PK), unique `version` (`uq_policy_versions_version`), JSONB `configuration`,
     `effective_at`, `created_at`, `created_by`, `is_active` with single-active partial unique index
     `ix_policy_versions_single_active`.
5. **`policy_decisions`**:
   - `decision_id` (UUID PK), nullable `complaint_id`, `policy_version` FK -> `policy_versions.version`
     (`fk_policy_decisions_policy_version`, `ON DELETE RESTRICT`), `category_code`,
     `subcategory_code`, `jurisdiction`, `taluka`, `confidence_input`, `confidence_threshold`,
     `sla_days`, JSONB `department_candidates`, `selected_department`, `requires_human_review`,
     `identity_hiding_required`, `sensitive`, `auto_resolution_allowed`, `permitted_actions`,
     `blocked_actions`, `decision_reasons`, `protected_identity_preview`, `requested_by_actor_id`,
     `requested_by_actor_type`, `requested_by_component_id`, `evaluated_by_component`, `created_at`.
   - DB check constraints `ck_policy_decisions_confidence_range`,
     `ck_policy_decisions_sensitive_guard`, and `ck_policy_decisions_never_auto_reject`
     (`NOT (permitted_actions ? 'auto_reject_complaint')`).
   - PostgreSQL immutability trigger `trg_policy_decisions_immutable` blocking `UPDATE` and `DELETE`.

---

## 5. Migration Details

- **Revision `0002_phase4_master_data`** (`backend/alembic/versions/0002_phase4_master_data_and_policy.py`,
  revises `0001_initial_schema`):
  - Safely widens existing `categories.code` and `complaints.category_code` columns from
    `VARCHAR(40)` to `VARCHAR(64)` to align DB widths with `ComplaintCreateRequest.category_code`
    without losing or altering existing Phase 1–3 records.
  - Creates all five Phase 4 tables, indexes, foreign keys, check constraints, and
    `trg_policy_decisions_immutable`.
  - Seeds baseline active `policy_versions` row `"2026.1.0"` (`confidence_threshold: 0.75`,
    `default_human_review: true`, `created_by: "system:migration_0002"`).
  - Clean `downgrade()` removes triggers, functions, and Phase 4 tables while preserving prior schema.
- **Category Compatibility Strategy:** Institutional imports upsert distinct parent `category_code`
  values into legacy `categories` inside the same transaction (without deleting historical rows),
  ensuring both existing temporary-category complaints and new institutional-category complaints
  satisfy foreign keys and remain readable even if master data changes later.

---

## 6. CSV Import Architecture

- Implemented strict CSV validation in `backend/app/master_data/csv_importer.py` and orchestration in
  `backend/app/services/master_data_service.py`:
  - Validates byte size (`MASTER_DATA_IMPORT_MAX_FILE_SIZE`), null bytes, row limits
    (`MASTER_DATA_IMPORT_MAX_ROWS`), header completeness, duplicate headers, column alignment, strict
    explicit booleans (`true`/`false`/`1`/`0`/`yes`/`no`), integer SLA bounds (`1..365`), JSON
    metadata syntax, non-credentialed webhook URLs, `(category_code, subcategory_code)` pairing,
    parent `category_name` consistency, intra-file duplicate codes, and FK department references.
  - Rejects conflicting category policy flags (e.g. `is_sensitive=true` with
    `requires_human_review=false`) rather than mutating source CSV data.
  - Supports **dry-run validation** (`force_dry_run` / `dry_run=True`), transactional persistence via
    `PostgreSQLMasterDataRepository.apply_import_batch(...)` with zero partial commits on errors,
    idempotent identical re-imports (`unchanged` counts), and explicit `update_strategy`
    (`preserve_existing` fails with `409 ConflictError` on attribute changes; `overwrite` safely
    updates and transitions `is_primary` mappings).

---

## 7. Policy Engine Architecture

- Isolated inside `backend/app/policy/` (`models.py` and `engine.py`) with zero dependency on
  FastAPI, Telegram, or LLM SDKs.
- Orchestrated by `PolicyService` (`backend/app/services/policy_service.py`), backed by
  `PolicyRepository` / `PostgreSQLPolicyRepository` (`backend/app/infrastructure/postgres_policy_repository.py`)
  and `InMemoryPolicyRepository` (`backend/app/infrastructure/policy_repository.py`).
- Persisted `PolicyDecision` models enforce safety invariants at Pydantic instantiation, inside
  `DeterministicPolicyEngine`, and inside PostgreSQL constraints/triggers.

---

## 8. All Deterministic Policy Rules

1. **Sensitive Grievances:** Mandatory `requires_human_review=True`, `auto_resolution_allowed=False`,
   `AUTO_CLOSE_COMPLAINT` and `ALLOW_AUTO_RESOLUTION` placed in `blocked_actions`, explicit reason
   recorded.
2. **Identity Hiding:** `identity_hiding_required=True` enables `MASK_IDENTITY`, masks protected
   identifiers via `mask_identifier(...)` and `apply_identity_hiding_policy(...)` in summaries/logs,
   and avoids claiming absolute mathematical anonymity.
3. **Missing or Inactive Categories:** Fails closed to `requires_human_review=True`, clears routed
   departments, blocks `AUTO_ROUTE_DEPARTMENT` / automation, and logs `category_missing_or_unknown`
   or `category_inactive`.
4. **Confidence Thresholds:** Missing (`None`) or below-threshold (`< policy_version.confidence_threshold`)
   classification confidence mandates human review and disables automated resolution.
5. **Department Routing:** Matches active mappings constrained by optional `jurisdiction` and
   `taluka`, ordering deterministically by `(is_primary DESC, priority ASC, department_code ASC)`.
   Missing matches or invalid jurisdictions prevent automatic routing and require human review
   without fabricating departments or assignees.
6. **No Automated Rejection:** `PolicyAction.AUTO_REJECT_COMPLAINT` is unconditionally listed in
   `blocked_actions` and forbidden in `permitted_actions` across Pydantic, engine, and PostgreSQL.
7. **Safe Resolution:** `auto_resolution_allowed=True` occurs only when an active non-sensitive
   category explicitly disables human review (`requires_human_review=False`), enables
   `auto_resolution_allowed=True`, resolves a valid department mapping, and meets the active
   confidence threshold.

---

## 9. API Endpoints Added

Registered under `/api/v1` in `backend/app/api/v1/router.py` via `backend/app/api/v1/master_data.py`
and `backend/app/api/v1/policy.py`:

- `GET /api/v1/categories` (paginated active categories, temporary fallback before import)
- `GET /api/v1/categories/{category_code}` (category details and sorted mappings)
- `GET /api/v1/departments` (paginated, filterable by `jurisdiction` and `taluka`)
- `GET /api/v1/departments/{department_code}` (department directory metadata)
- `POST /api/v1/admin/master-data/validate` (dry-run CSV validation summary)
- `POST /api/v1/admin/master-data/import` (transactional CSV import)
- `POST /api/v1/policy/evaluate` (deterministic policy evaluation & audit persistence)
- `GET /api/v1/policy/decisions/{decision_id}` (historical immutable policy decision lookup)
- `GET /api/v1/policy/versions` (paginated policy configuration versions)
- `POST /api/v1/policy/versions` (register and optionally activate a new policy version)

---

## 10. RBAC & Privacy Decisions

- All endpoints use fail-closed `require_roles(...)` (`401` on unauthenticated calls, `403` on
  insufficient roles).
- `POST /api/v1/admin/master-data/validate`, `POST /api/v1/admin/master-data/import`, and
  `POST /api/v1/policy/versions` are strictly restricted to `Role.ADMIN`.
- `POST /api/v1/policy/evaluate` is restricted to `Role.OFFICER`, `Role.SUPERVISOR`, `Role.ADMIN`,
  and `Role.AI_SYSTEM`.
- `GET /api/v1/departments`, `GET /api/v1/departments/{department_code}`,
  `GET /api/v1/policy/decisions/{decision_id}`, and `GET /api/v1/policy/versions` are restricted
  to `Role.OFFICER`, `Role.SUPERVISOR`, and `Role.ADMIN` (blocking `Role.STUDENT` with `403`).
- `Role.STUDENT` can access active `GET /api/v1/categories` and `GET /api/v1/categories/{category_code}`,
  with internal `default_assignee` stripped (`None`) and `include_inactive=True` blocked (`403`).
- `GET /api/v1/policy/decisions/{decision_id}` and `POST /api/v1/policy/evaluate` mask
  `requested_by_actor_id` whenever `identity_hiding_required=True` or `is_confidential_masked=True`.
- Synthetic `mock_webhook_endpoint` URLs are validated to exclude credentials and are never invoked.

---

## 11. Audit Behavior

- Every `PolicyService.evaluate(...)` invocation atomically writes a `PolicyDecision` row and an
  append-only `AuditEntry` (`action="policy_evaluated"`):
  - Deterministic engine evaluation records `ActorType.SYSTEM` with
    `component_id="deterministic_policy_engine"`.
  - When an `ActorType.AI_SYSTEM` caller initiates evaluation, the requesting component ID and actor
    type are preserved distinctly in `requested_by_actor_type` and `requested_by_component_id`.
  - Audit metadata records `decision_id`, `policy_version`, `category_code`, `subcategory_code`,
    `department_candidates`, `selected_department`, `confidence_input`, `confidence_threshold`,
    `sensitive`, `identity_hiding_required`, `requires_human_review`, `auto_resolution_allowed`,
    `permitted_actions`, `blocked_actions`, `decision_reasons`, and masked requester references.
  - Raw complaint descriptions are excluded explicitly and stripped by `PostgreSQLAuditSink`.
- CSV imports (`action="master_data_imported"`) and policy version changes
  (`action="policy_version_created"`) are likewise recorded inside their transactions.
- Phase 3 `trg_audit_logs_immutable` and Phase 4 `trg_policy_decisions_immutable` triggers enforce
  append-only immutability at the PostgreSQL layer.

---

## 12. Exact Files Created & Modified in Phase 4

- **Created:**
  - `PHASE_4_REPORT.md`
  - `backend/alembic/versions/0002_phase4_master_data_and_policy.py`
  - `backend/app/api/v1/master_data.py`
  - `backend/app/api/v1/policy.py`
  - `backend/app/infrastructure/master_data_repository.py`
  - `backend/app/infrastructure/policy_repository.py`
  - `backend/app/infrastructure/postgres_master_data_repository.py`
  - `backend/app/infrastructure/postgres_policy_repository.py`
  - `backend/app/interfaces/master_data.py`
  - `backend/app/interfaces/policy.py`
  - `backend/app/master_data/__init__.py`
  - `backend/app/master_data/csv_importer.py`
  - `backend/app/models/master_data.py`
  - `backend/app/policy/__init__.py`
  - `backend/app/policy/engine.py`
  - `backend/app/policy/models.py`
  - `backend/app/schemas/master_data.py`
  - `backend/app/schemas/policy.py`
  - `backend/app/services/master_data_service.py`
  - `backend/app/services/policy_service.py`
  - `backend/tests/integration/test_phase4_master_data_policy_api.py`
  - `backend/tests/integration/test_postgres_locking.py`
  - `backend/tests/unit/test_master_data_csv_and_service.py`
  - `backend/tests/unit/test_policy_engine.py`
- **Modified:**
  - `.env.example`
  - `README.md`
  - `docs/ARCHITECTURE.md`
  - `backend/app/api/container.py`
  - `backend/app/api/dependencies.py`
  - `backend/app/api/v1/router.py`
  - `backend/app/core/config.py`
  - `backend/app/database/engine.py`
  - `backend/app/database/tables.py`
  - `backend/app/models/complaint.py`
  - `backend/app/services/complaint_service.py`
  - `backend/tests/conftest.py`
  - `backend/tests/integration/test_migrations.py`

---

## 13. Verification Classification

| Capability | Status | Details |
| :--- | :--- | :--- |
| Transaction-scoped `pg_advisory_xact_lock`, cancellation/exception release, cross-manager concurrency, pool reuse | **Implemented & Tested Live (Local PostgreSQL)** | Verified with `pgserver` + `pg_locks` inspection in `test_postgres_locking.py` |
| Additive Alembic `0002_phase4_master_data` schema, constraints, immutable triggers, complaint preservation | **Implemented & Tested Live (Local PostgreSQL)** | Verified with clean `0 -> head`, `0001 -> 0002`, and `downgrade base -> head` in `test_migrations.py` |
| CSV validation, dry-run, transactional atomic import, idempotency, `preserve_existing`/`overwrite` strategies | **Implemented & Tested (Synthetic Data Only)** | Verified against `InMemoryMasterDataRepository` and `PostgreSQLMasterDataRepository` using synthetic CSVs |
| Deterministic policy Rules 1–7, historical version immutability, RBAC APIs, Telegram/Complaint integration, outage `503` safety | **Implemented & Tested Live (Local PostgreSQL)** | Verified in `test_policy_engine.py`, `test_phase4_master_data_policy_api.py`, and `verify_live_restart.py` |
| Official institutional datasets (`grievance_category_master.csv`, `department_directory.csv`) | **Missing / Not Imported** | Actual institutional CSV files were absent from repo; temporary Phase 2 catalogue retained as fallback |
| HTTP `AuthVerifier` token resolution & Telegram Bot API network delivery in tests | **Mocked / Test Substitutes** | `StubAuthVerifier` for test bearer actors; `RecordingReplySender` for Telegram outbound actions |
| Supabase live cloud connectivity, WhatsApp, LangGraph, `pgvector` RAG, XGBoost, Langfuse, UI | **Deferred to Phase 5+** | Intentionally out of scope |

---

## 14. Commands Executed, Quality Gates & Test Results

Executed from `backend/` (`Python 3.11.18`, `PYTHONPATH=.venv\site-packages;.` with `BypassSandbox: true` for asyncio/pgserver tests) after all final code, configuration, and documentation edits:

1. **Ruff format check (`python -m ruff format --check app tests alembic`)**:
   - **Result:** Exit `0` — `105 files already formatted`.
2. **Ruff lint (`python -m ruff check app tests alembic`)**:
   - **Result:** Exit `0` — `All checks passed!`.
3. **Strict MyPy (`python -m mypy`)**:
   - **Result:** Exit `0` — `Success: no issues found in 105 source files`.
4. **Phase 1 Regression Suite**:
   - Command: `python -m pytest tests/unit/test_audit.py tests/unit/test_config.py tests/unit/test_environment_isolation.py tests/unit/test_errors.py tests/unit/test_ids.py tests/unit/test_logging.py tests/unit/test_security.py tests/integration/test_app_di_and_errors.py tests/integration/test_health.py tests/integration/test_meta.py -q`
   - **Result:** `61 passed, 1 warning in 1.34s`.
5. **Phase 2 Regression Suite**:
   - Command: `python -m pytest tests/unit/test_telegram_conversation.py tests/unit/test_complaint_service.py tests/unit/test_telegram_security.py tests/integration/test_telegram_flow.py -q`
   - **Result:** `25 passed, 1 warning in 1.23s`.
6. **Phase 3, Advisory Lock & Migration Regression Suite**:
   - Command: `python -m pytest tests/unit/test_database_config.py tests/integration/test_migrations.py tests/integration/test_postgres_locking.py tests/integration/test_postgres_persistence.py -v`
   - **Result:** `15 passed, 1 warning in 26.83s` (`test_database_config.py`: 4 passed; `test_migrations.py`: 2 passed; `test_postgres_locking.py`: 2 passed; `test_postgres_persistence.py`: 7 passed).
7. **Phase 4 Master Data, Policy Engine & API/RBAC Suite**:
   - Command: `python -m pytest tests/unit/test_master_data_csv_and_service.py tests/unit/test_policy_engine.py tests/integration/test_phase4_master_data_policy_api.py -v`
   - **Result:** `14 passed, 1 warning in 6.05s` (`test_master_data_csv_and_service.py`: 9 passed; `test_policy_engine.py`: 2 passed; `test_phase4_master_data_policy_api.py`: 3 passed).
8. **Full Pytest Suite (`python -m pytest -v`)**:
   - **Result:** `115 passed, 1 warning in 42.98s` (`0` failed, `0` skipped; pre-existing warning is `StarletteDeprecationWarning` in `fastapi/testclient.py`).
9. **Live FastAPI Startup, Migrations & Restart Verification (`verify_live_restart.py`)**:
   - Executed `python -m alembic upgrade head` (`0001` + `0002`, `ALEMBIC_OK: True`), probed two live `uvicorn app.main:app` instances across a full `pgserver` shutdown/restart (`GET /health` -> `200`, `GET /api/v1/health/ready` -> `200` `database: ok`), and verified complaint `HF-2026-2528RMFQ` and an in-progress Hindi draft survived restart (`RESTART_VERIFIED_OK`).
10. **Git Diff & Secret Scan**:
    - Verified `git diff README.md`, `git status --short -u`, `git ls-files` (`.env` and `.pgdata/` untracked), and `git grep` secret regex scan (zero leaked tokens or live DB credentials).

---

## 15. Known Limitations & Deferred Features

- Official `grievance_category_master.csv` and `department_directory.csv` are not present in the
  repository; institutional category/department routing operates only after those CSVs are supplied
  and imported (until then, policy deterministically requires human review for unimported categories).
- Newly imported categories without localized Hindi/Marathi CSV translations default their channel
  display labels to `category_name` cleanly.
- Deferred to Phase 5+: WhatsApp Cloud API, LangGraph multi-agent orchestration, LLM triage
  classifiers, `pgvector` semantic similarity/RAG, duplicate incident clustering, XGBoost / SLA
  prediction, Langfuse tracing, voice intake, external webhook delivery, and Next.js frontend UI.

---

## 16. Scope Compliance Confirmation

Confirmed: **Phase 4 only** has been implemented and verified. Zero Phase 5+ features (WhatsApp,
LangGraph, LLM agents, embeddings/`pgvector`, duplicate detection, XGBoost, Langfuse, frontend UI,
voice, or external webhook dispatch) were implemented.
