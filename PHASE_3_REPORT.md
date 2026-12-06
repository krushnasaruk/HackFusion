# HackFusion — Phase 3 Report: Durable Database & Persistence Layer

## 1. Objective & Scope Status

Phase 3 replaces the temporary process-local `InMemoryComplaintRepository`, `InMemoryAuditSink`,
`InMemoryCategoryRepository`, and `InMemoryConversationStore` defaults with a durable asynchronous
**PostgreSQL + Alembic** persistence layer compatible with both standalone local PostgreSQL and future
hosted Supabase PostgreSQL deployments, while preserving every Phase 1 and Phase 2 domain invariant,
complaint ID format (`HF-YYYY-XXXXXXXX`), `AI_SYSTEM` audit contract, RBAC guard, and multilingual
Telegram intake workflow.

Only **Phase 3** was implemented. All Phase 4+ capabilities remain deferred.

---

## 2. Host Environment Findings & Dependency Pinning

- Host inspection confirmed neither Docker, WSL, nor a system PostgreSQL service was pre-installed
  on Windows.
- On Windows Smart App Control (`WinError 4551`), binary extensions shipped in newer releases
  (`sqlalchemy 2.1.9`, `asyncpg 0.32.0`) and copied `.venv\Scripts\python.exe` launchers are blocked.
- Dependencies in `backend/requirements.txt`, `backend/requirements-dev.txt`, and
  `backend/pyproject.toml` were therefore pinned to verified Windows-compatible versions:
  - `sqlalchemy>=2.0.0,<2.1.0` (`2.0.58`)
  - `asyncpg>=0.29.0,<0.31.0` (`0.30.0`)
  - `alembic>=1.13.0,<2.0.0` (`1.20.1`)
  - `greenlet>=3.0.0` (`3.5.6`)
  - `pgserver>=0.1.4` (`0.1.4`, development dependency for zero-Docker local PostgreSQL tests)
- `.gitignore` excludes `.env`, `.venv/`, and `.pgdata/`.

---

## 3. Database Schema & Migrations

### SQLAlchemy Core Metadata (`backend/app/database/tables.py`)

Four PostgreSQL tables and explicit constraints/indexes are defined using `NAMING_CONVENTION` so
tables and constraints remain consistent across migrations and queries:

1. **`categories`**
   - Primary key `code` (`VARCHAR(40)`), multilingual labels `label_en`, `label_hi`, `label_mr`,
     `is_active`, `sort_order`, `created_at`, `updated_at`.
   - Non-empty check constraints on `code` and localized labels.
2. **`complaints`**
   - UUID primary key `id`, unique `complaint_id` (`uq_complaints_complaint_id`), `channel`,
     `channel_user_key`, `channel_identity_verified`, `language`, FK `category_code -> categories.code`
     (`fk_complaints_category_code_categories`, `ON DELETE RESTRICT`), `category_label`,
     `description`, `location`, `urgency`, `status`, `confirmed_by_submitter`,
     `submission_idempotency_key`, `created_at`, `updated_at`.
   - Check constraints enforcing `confirmed_by_submitter IS TRUE` (`ck_complaints_confirmed_true`),
     allowed channel/language/urgency/status enums, and non-blank text fields.
   - Partial unique index `ix_complaints_idempotency_unique` on
     `(channel, channel_user_key, submission_idempotency_key)` where
     `submission_idempotency_key IS NOT NULL`.
   - Query indexes `ix_complaints_channel_user_created`, `ix_complaints_status`, and
     `ix_complaints_created_at`.
3. **`conversation_sessions`**
   - UUID primary key `id`, unique `(channel, channel_user_key)` constraint
     (`uq_conversation_sessions_channel_user`), `current_state`, `selected_language`, JSONB
     `draft_payload`, `submission_idempotency_key`, `created_at`, `updated_at`, `expires_at`.
   - Valid enum/state check constraints and partial expiration index
     `ix_conversation_sessions_expires_at`.
4. **`audit_logs`**
   - UUID primary key `id`, `actor_type`, `actor_id`, `action`, `entity_type`, `entity_id`,
     `component_id`, `reason`, `confidence`, `request_id`, JSONB `metadata`, `created_at`.
   - Check constraints validating `actor_type`, `confidence` bounds (`[0.0, 1.0]`), and database-level
     `AI_SYSTEM` invariants (`ck_audit_logs_ai_system_invariants` requiring non-empty `component_id`
     and `reason` when `actor_type = 'ai_system'`).
   - Query indexes `ix_audit_logs_entity` and `ix_audit_logs_created_at`.

### Alembic Async Migrations (`backend/alembic.ini`, `backend/alembic/env.py`, `backend/alembic/versions/0001_initial_schema.py`)

- Async online migrations normalize `DATABASE_URL` through `build_asyncpg_engine_config(...)`.
- `0001_initial_schema` creates all 4 tables, indexes, constraints, the PostgreSQL append-only audit
  trigger `trg_audit_logs_immutable` (`prevent_audit_log_mutation()` blocking `UPDATE` and `DELETE` on
  `audit_logs`), and seeds `TEMPORARY_CATEGORY_CATALOGUE` *(still explicitly temporary until the
  institutional category master is integrated later)*.
- `alembic.ini` configures `path_separator = os` and `version_path_separator = os` so Windows paths
  containing spaces run cleanly without deprecation warnings.
- Clean `upgrade head`, repeated `upgrade head` idempotency, and `downgrade base` -> `upgrade head`
  were verified against a clean `pgserver` PostgreSQL database.

---

## 4. Engine Lifecycle, Transactions, Concurrency & Outage Safety

- **URL & SSL Normalization (`backend/app/database/url.py`)**:
  - `build_asyncpg_engine_config(...)` converts `postgres://`, `postgresql://`, and
    `postgresql+psycopg://` URLs into `postgresql+asyncpg://`, moves `sslmode` into
    `connect_args["ssl"]`, validates SSL mode names and Postgres schemes, and never exposes URL
    credentials in validation error messages.
- **Engine & Transactions (`backend/app/database/engine.py`)**:
  - `DatabaseManager` lazily creates the pooled async SQLAlchemy engine (`database_pool_size`,
    `database_max_overflow`, `pool_pre_ping=True`, `pool_recycle=1800`, `database_connect_timeout`),
    executes readiness probes via `PostgreSQLDatabaseProbe.ping()` (`SELECT 1`), scopes active async
    transactions through `ContextVar` (`transaction()` / `session_scope()`), runs `pg_advisory_lock`,
    and disposes pools cleanly via `await container.aclose()` on FastAPI shutdown and Telegram polling
    exit.
  - `ComplaintService` wraps complaint creation and status transitions in `TransactionManager` so
    complaint writes and `AuditEntry` writes commit or roll back atomically.
- **PostgreSQL Repositories & Locking (`backend/app/infrastructure/postgres_repositories.py`)**:
  - `PostgreSQLComplaintRepository` runs inserts inside a SQLAlchemy SAVEPOINT (`begin_nested()`) so
    concurrent duplicate idempotency keys trigger `IntegrityError`, roll back only the savepoint, and
    return the committed original record cleanly.
  - `PostgreSQLConversationStore` combines per-process `asyncio.Lock` with PostgreSQL transaction-scoped
    `pg_advisory_lock` inside `user_lock(...)`, persists/restores active drafts across restarts, and
    purges drafts on completion, cancellation, or expiration.
  - `PostgreSQLAuditSink` sanitizes metadata via `redact_sensitive_fields(...)` and strips
    `"description"` keys before persistence.
- **Fail-Closed Configuration & Outages (`backend/app/core/config.py`, `backend/app/api/container.py`, `backend/app/channels/telegram/handlers.py`)**:
  - `Settings.resolved_persistence_backend` chooses `"postgres"` whenever `PERSISTENCE_BACKEND=postgres`,
    `DATABASE_URL` is configured, or `ENVIRONMENT=production`; `"memory"` is rejected in `production`.
  - When `"postgres"` is active without `DATABASE_URL` or PostgreSQL is unreachable, `GET /health`
    stays `200`, `GET /api/v1/health/ready` returns `503` (`service_unavailable`), API writes return
    `503` (`database_unavailable` / `database_not_configured`), Telegram handlers return generic
    localized error messages (with `try/except` enclosing `user_lock(...)`), and zero passwords,
    ports, or SQL statements appear in HTTP responses or logs.

---

## 5. Verification Classification (Explicit Honesty Matrix)

| Capability | Classification | Evidence |
| :--- | :--- | :--- |
| PostgreSQL schema, FK/Check constraints, immutable `audit_logs` trigger, temp category seed, Alembic `upgrade`/`downgrade` | **Implemented & Tested Live (Local PostgreSQL)** | `test_migrations.py` against `pgserver` + `alembic upgrade head` in live script |
| Complaint CRUD, pagination, status transitions, DB idempotency under concurrency, atomic rollback on audit failure | **Implemented & Tested Live (Local PostgreSQL)** | `test_postgres_persistence.py` against `pgserver` |
| Process restart durability (complaints, audit logs, and mid-draft Telegram sessions) | **Implemented & Tested Live (Local PostgreSQL + Uvicorn)** | `test_postgres_persistence.py` + `verify_live_restart.py` (`HF-2026-D82FVAAT` + mid-draft Hindi session survived full `pgserver` + subprocess restart) |
| Fail-closed startup, outage `503` behavior, secret redaction, URL/SSL normalization | **Implemented & Tested** | `test_database_config.py`, `test_postgres_persistence.py`, `test_health.py` |
| Hosted Supabase cloud connection (`*.supabase.co`, TLS `sslmode=require`) | **Implemented & Compatible (Not Tested Live)** | Verified via unit URL/SSL normalization tests only; no live Supabase account/network call was executed |
| HTTP `/api/v1/complaints` RBAC & Telegram Bot API outbound delivery during tests | **Verified with Test Substitutes** | `StubAuthVerifier` for HTTP user identity in tests; `_RecordingSender` capturing Telegram actions instead of live Telegram network calls |
| WhatsApp, institutional auth/category master, `pgvector` RAG, LangGraph, XGBoost, Langfuse, voice, frontend UI | **Deferred to Phase 4+** | Intentionally out of scope |

---

## 6. Automated Test, Quality Gate, and Live Verification Results

All checks below were executed after all Phase 3 code, test, migration, `.env.example`, and
documentation edits were completed (`backend\` working directory, Python `3.11.18`,
`PYTHONPATH=.venv\site-packages;.`):

1. **Formatting (`ruff format --check app tests alembic`)**:
   - **Result:** Exit `0` — `82 files already formatted`.
2. **Linting (`ruff check app tests alembic`)**:
   - **Result:** Exit `0` — `All checks passed!`.
3. **Static Type Checking (`mypy` strict)**:
   - **Result:** Exit `0` — `Success: no issues found in 82 source files`.
4. **Phase 1 Regression Suite**:
   - Command: `pytest tests/unit/test_audit.py tests/unit/test_config.py tests/unit/test_environment_isolation.py tests/unit/test_errors.py tests/unit/test_ids.py tests/unit/test_logging.py tests/unit/test_security.py tests/integration/test_app_di_and_errors.py tests/integration/test_health.py tests/integration/test_meta.py -v`
   - **Result:** `61 passed, 1 warning in 0.59s`.
5. **Phase 2 Regression Suite**:
   - Command: `pytest tests/unit/test_telegram_conversation.py tests/unit/test_complaint_service.py tests/unit/test_telegram_security.py tests/integration/test_telegram_flow.py -v`
   - **Result:** `25 passed, 1 warning in 1.19s`.
6. **Phase 3 Unit, Migration & PostgreSQL Integration Suite**:
   - Command: `pytest tests/unit/test_database_config.py tests/integration/test_migrations.py tests/integration/test_postgres_persistence.py -v`
   - **Result:** `12 passed, 1 warning in 18.85s` (`test_database_config.py`: 4 passed; `test_migrations.py`: 1 passed; `test_postgres_persistence.py`: 7 passed).
7. **Full Automated Pytest Suite (`pytest -v`)**:
   - **Result:** `98 passed, 1 warning in 23.48s` (`0` failed, `0` skipped).
   - *(Pre-existing warning observed in all runs: `StarletteDeprecationWarning` inside `fastapi/testclient.py` regarding `httpx`/`httpx2`; no Alembic deprecation warnings remain.)*
8. **Live Uvicorn + Alembic CLI + PostgreSQL Restart Probe (`verify_live_restart.py`)**:
   - Ran `python -m alembic upgrade head` against fresh `pgserver` instance #1 (`ALEMBIC_OK: True`).
   - Started `uvicorn app.main:app` #1 and probed `GET /health` -> `200` (`status: ok`) and `GET /api/v1/health/ready` -> `200` (`checks.database.status: ok`).
   - Submitted English complaint `HF-2026-D82FVAAT` and started an incomplete Hindi draft in Subprocess A, then stopped `pgserver` #1 completely.
   - Restarted `pgserver` #2 on the same data directory, booted `uvicorn app.main:app` #2 (`GET /health` -> `200`, `GET /api/v1/health/ready` -> `200`), queried `/status HF-2026-D82FVAAT`, and advanced the Hindi draft from persisted `CATEGORY` step to `LOCATION` (`RESTART_VERIFIED_OK`).
9. **Security & Repository Hygiene (`git ls-files`, `git grep`)**:
   - Verified `.env`, `backend/.env`, and `.pgdata/` are ignored by Git and untracked.
   - Secret regex scan across non-test/non-template tracked and untracked source files returned zero leaked credentials, bot tokens, or live connection strings.

---

## 7. Next Phase Boundary

Phase 3 is complete and verified. **Do not start Phase 4** (institutional category/auth integration,
`pgvector`, LangGraph agents, WhatsApp, Langfuse, or frontend work) without explicit human approval.
