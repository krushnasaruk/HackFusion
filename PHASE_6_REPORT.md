# HackFusion — Phase 6 Report: Historical Intelligence, RAG & Duplicate Incident Detection

## 1. Phase Objective & Guiding Invariant

Implement **Phase 6 only** to introduce institutional memory into HackFusion: semantic `pgvector` indexing, seeded synthetic historical ingestion, grounded historical RAG evidence retrieval, explainable multi-signal duplicate candidate scoring, and advisory-locked incident grouping without sacrificing individual complaint records or bypassing deterministic safety gates.

**Guiding Principle:** **Historical evidence informs decisions. It does not make decisions.**

No Phase 7+ features (WhatsApp Cloud API, voice intake/transcription, XGBoost SLA/resolution prediction, predictive escalation, autonomous resolution/rejection/closure/notifications, external live webhooks, remote Langfuse cloud export, or frontend dashboards) were implemented.

---

## 2. Synthetic Historical Dataset (`datasets/`, `scripts/`)

Because real institutional historical grievance archives are absent from the repository, Phase 6 includes a reproducible, explicitly synthetic benchmark dataset with **zero PII**:

- **Generator Script:** `scripts/generate_mock_grievance_history.py` (`RANDOM_SEED = 20260601`, `DEFAULT_RECORD_COUNT = 800`, `SOURCE_TYPE = "synthetic_seed_v1"`).
- **Generated Dataset:** `datasets/mock_grievance_history.csv` (`800` records `HIST-0001` through `HIST-0800`; all rows carry `is_synthetic="true"`, `source_type="synthetic_seed_v1"`, synthetic categories prefixed `synthetic_*`, synthetic departments `SYNTH_DEPT_*`, zero real emails/phones/names/student IDs).
- **Documentation:** `datasets/DATA_DICTIONARY.md` documenting columns, deterministic cluster scenarios (recurring `Hostel Block B` water cases, cross-locality `garbage_collection` comparisons, `electrical_fault` vocabulary decoys, and confidential `harassment_report` entries).

---

## 3. PostgreSQL `pgvector` Extension, Schema & Migration (`0004`)

- **Runtime Feasibility Verified Live:** Bundled local PostgreSQL (`PostgreSQL 16.2`) includes `pgvector` extension version `0.6.2`. Added Python bindings `pgvector>=0.3.6,<0.5.0` (installed `pgvector-0.4.2` + `numpy-2.4.6`) in `backend/requirements.txt` and `backend/pyproject.toml`.
- **Additive Alembic Migration:** `backend/alembic/versions/0004_phase6_historical_pgvector_incidents.py` (revision `0004_phase6_pgvector_incidents`, revises `0003_phase5_clarification`):
  - Enables `CREATE EXTENSION IF NOT EXISTS vector`.
  - Creates 7 additive tables:
    1. `historical_imports` — batch metadata, `source_version` uniqueness, SHA-256 checksum idempotency, insert/update/skip counts, and `update_strategy` check (`preserve_existing` / `overwrite`).
    2. `historical_cases` — normalized historical cases preserving `is_synthetic`, `is_sensitive`, `content_hash`, locality/landmark/jurisdiction/taluka, and resolution metadata.
    3. `historical_case_embeddings` — `Vector(384)` column with HNSW index `ix_historical_case_embeddings_hnsw` (`USING hnsw (embedding vector_cosine_ops)`), `embedding_model`, `embedding_dimensions`, and `content_hash`.
    4. `complaint_embeddings` — `Vector(384)` column linked to `complaints.complaint_id` with HNSW index `ix_complaint_embeddings_hnsw` (`USING hnsw (embedding vector_cosine_ops)`).
    5. `incidents` — operational incident clusters (`status`, `category_code`, locality/jurisdiction/taluka, `complaint_count`).
    6. `incident_complaints` — join table with `UNIQUE (incident_id, complaint_id)` ensuring every complaint remains an independent record with its own ID, lifecycle status, and audit history.
    7. `duplicate_candidates` — persisted candidate pair evaluations recording `outcome`, `overall_score`, and normalized signal breakdowns (`semantic_similarity`, `geographic_score`, `temporal_score`, `category_score`).

---

## 4. Provider-Independent Embeddings & Rebuilding (`backend/app/embeddings/`)

- **Provider Contract (`providers/base.py`):** Vendor-neutral `EmbeddingProvider` protocol with normalized errors (`EmbeddingProviderUnavailableError`, `EmbeddingProviderTimeoutError`, `EmbeddingDimensionMismatchError`, `EmbeddingInvalidOutputError`).
- **Deterministic Mock & Fail-Closed Factory (`providers/mock.py`, `providers/factory.py`):**
  - `MockEmbeddingProvider` (`EMBEDDING_PROVIDER=mock`, `EMBEDDING_MODEL=mock-grievance-embedding`, `EMBEDDING_DIMENSIONS=384`) produces deterministic unit-normalized semantic-axis + hashed 3-gram vectors supporting English, Hindi, and Marathi tokens plus explicit fault-injection modes (`unavailable`, `timeout`, `wrong_dimensions`, `nan_vector`).
  - `UnavailableEmbeddingProvider` fails closed when `embedding_provider="disabled"` or when remote HTTP/BGE providers lack explicit endpoints/credentials.
- **Bounded Execution Service (`services/embedding_service.py`):** Validates configured dimensions (`384` active schema parity), chunks batches by `embedding_batch_size`, enforces `embedding_request_timeout_seconds`, computes deterministic `content_hash` (`models.py`), and emits `ActorType.AI_SYSTEM` audit records without logging raw text.
- **Incremental & Force Rebuild (`HistoricalImportService.rebuild_embeddings`):** Reuses unchanged hashes without calling the provider again, regenerates stale/changed hashes, and supports full rebuilds across `all`, `historical`, or `complaints`.

---

## 5. Historical CSV Ingestion, RAG Retrieval & AI Triage Integration (`backend/app/historical/`, `backend/app/ai/`)

- **Historical CSV Validator & Transactional Importer (`csv_importer.py`, `import_service.py`):**
  - Supports dry-run preview (`dry_run=True`), full rollback on validation errors (missing required headers, duplicate `historical_case_id` rows, invalid timestamps, invalid `is_synthetic` flags), SHA-256 idempotent replay detection, and `preserve_existing` vs `overwrite` conflict strategies.
- **Grounded RAG Retrieval & Safety (`retrieval_service.py`):**
  - Uses pgvector cosine similarity (`1 - (embedding <=> query_vector)`) over a broad top-candidate pool (`min(150, max(top_k * 20, 100))`), reranking with geographic alignment, category alignment, and resolution precedent status without hiding cross-locality matches.
  - Sanitizes untrusted historical descriptions and summaries against `<script>` / HTML / prompt-injection patterns (`untrusted_content_sanitized=True`), masks sensitive cases/localities (`[Confidential ...]`, `[REDACTED]`), attaches cited `source_case_ids`, surfaces explicit cross-locality limitations, and attaches explicit non-guarantee disclaimers.
  - Returns empty evidence packages when `historical_rag_enabled=False` or when matches fall below `min_similarity` (zero fabricated citations).
- **Post-Policy AI Triage Integration (`app/ai/services/ai_triage_service.py`, `app/api/v1/ai.py`):**
  - Historical RAG enrichment runs only *after* `DeterministicPolicyEngine` evaluation succeeds inside `AITriageService` and is skipped when `include_historical_evidence=False`.
  - On `POST /api/v1/ai/triage`, `Role.STUDENT` callers never invoke RAG queries and receive `historical_evidence=None`; authorized `OFFICER`, `SUPERVISOR`, `ADMIN`, and `AI_SYSTEM` callers receive cited historical evidence alongside policy decisions.
  - Emits `ActorType.AI_SYSTEM` audit events (`historical_rag_searched`) and sanitized local `StructuredLocalTracer` spans (`ai.historical.rag_search`) when `observability_enabled=True`.

---

## 6. Explainable Duplicate Detection & Non-Destructive Incident Grouping

- **Multi-Signal Duplicate Scoring (`duplicate_detection_service.py`):**
  - Evaluates semantic similarity, geographic specificity/match (`locality`/`landmark` match while downgrading generic terms such as `"Campus"`), category match, and temporal proximity (`duplicate_temporal_window_hours`).
  - Produces bounded outcomes: `LIKELY_DUPLICATE`, `RELATED_INCIDENT`, `SIMILAR_BUT_DISTINCT`, or `INSUFFICIENT_EVIDENCE`, always setting `auto_merged_or_rejected=False` and `requires_officer_review=True`.
- **Advisory-Locked Incident Grouping (`incident_service.py`):**
  - Serializes complaint-linking writes under `DatabaseManager.advisory_lock(...)` (`pg_advisory_xact_lock`), preserving every individual canonical `HF-YYYY-XXXXXXXX` complaint record, status, and timeline.
  - Masks citizen identifiers inside incident member listings (`list_incident_complaints`) and audits creation, linking, and unlinking (`DELETE /api/v1/incidents/{incident_id}/complaints/{complaint_id}`) cleanly.

---

## 7. API Endpoints, RBAC & Configuration

All Phase 6 endpoints sit under `/api/v1` and fail closed (`401`/`403`) on unauthenticated or unauthorized access:

- **Admin Historical & Embeddings (`Role.ADMIN` only):**
  - `POST /api/v1/admin/historical/validate`
  - `POST /api/v1/admin/historical/import`
  - `GET /api/v1/admin/historical/imports`
  - `POST /api/v1/admin/embeddings/rebuild`
  - `GET /api/v1/admin/embeddings/status`
- **Staff Historical & RAG Lookup (`Role.OFFICER`, `Role.SUPERVISOR`, `Role.ADMIN`):**
  - `GET /api/v1/historical/cases`
  - `GET /api/v1/historical/cases/{historical_case_id}`
  - `POST /api/v1/historical/search`
  - `POST /api/v1/historical/compare`
- **Complaint Duplicate Evaluation (`Role.OFFICER`, `Role.SUPERVISOR`, `Role.ADMIN`):**
  - `POST /api/v1/complaints/{complaint_id}/duplicate-check`
  - `GET /api/v1/complaints/{complaint_id}/related`
- **Incident Grouping (`Role.OFFICER`, `Role.SUPERVISOR`, `Role.ADMIN`):**
  - `GET /api/v1/incidents`
  - `POST /api/v1/incidents`
  - `GET /api/v1/incidents/{incident_id}`
  - `GET /api/v1/incidents/{incident_id}/complaints`
  - `POST /api/v1/incidents/{incident_id}/complaints`
  - `DELETE /api/v1/incidents/{incident_id}/complaints/{complaint_id}`
- **Configuration (`.env.example` & `backend/app/core/config.py`):** Added validated settings for `EMBEDDING_*`, `HISTORICAL_RAG_*`, `DUPLICATE_*` (enforcing `duplicate_related_threshold < duplicate_likely_threshold` and positive weights), and `HISTORICAL_IMPORT_*`.

---

## 8. Files Added and Modified

- **Added:**
  - `datasets/DATA_DICTIONARY.md`
  - `datasets/mock_grievance_history.csv`
  - `scripts/generate_mock_grievance_history.py`
  - `backend/alembic/versions/0004_phase6_historical_pgvector_incidents.py`
  - `backend/app/embeddings/__init__.py`
  - `backend/app/embeddings/models.py`
  - `backend/app/embeddings/providers/__init__.py`
  - `backend/app/embeddings/providers/base.py`
  - `backend/app/embeddings/providers/factory.py`
  - `backend/app/embeddings/providers/mock.py`
  - `backend/app/embeddings/services/__init__.py`
  - `backend/app/embeddings/services/embedding_service.py`
  - `backend/app/models/historical.py`
  - `backend/app/interfaces/historical.py`
  - `backend/app/schemas/historical.py`
  - `backend/app/historical/__init__.py`
  - `backend/app/historical/csv_importer.py`
  - `backend/app/historical/services/__init__.py`
  - `backend/app/historical/services/import_service.py`
  - `backend/app/historical/services/retrieval_service.py`
  - `backend/app/historical/services/duplicate_detection_service.py`
  - `backend/app/historical/services/incident_service.py`
  - `backend/app/infrastructure/historical_repository.py`
  - `backend/app/infrastructure/postgres_historical_repository.py`
  - `backend/app/api/v1/historical.py`
  - `backend/tests/unit/test_historical_import_and_embeddings.py`
  - `backend/tests/unit/test_rag_duplicate_and_incidents.py`
  - `backend/tests/integration/test_phase6_pgvector_rag_and_api.py`
  - `PHASE_6_REPORT.md`
- **Modified:**
  - `.env.example`
  - `README.md`
  - `docs/ARCHITECTURE.md`
  - `backend/requirements.txt`
  - `backend/pyproject.toml`
  - `backend/app/core/config.py`
  - `backend/app/database/tables.py`
  - `backend/app/ai/models.py`
  - `backend/app/ai/services/ai_triage_service.py`
  - `backend/app/schemas/ai.py`
  - `backend/app/api/v1/ai.py`
  - `backend/app/api/v1/complaints.py`
  - `backend/app/api/v1/router.py`
  - `backend/app/api/container.py`
  - `backend/app/api/dependencies.py`
  - `backend/tests/conftest.py`
  - `backend/tests/integration/test_migrations.py`

---

## 9. Verification Classification (Live vs Mocked vs Deferred)

| Capability | Status | Details |
| :--- | :--- | :--- |
| PostgreSQL `pgvector` (`0.6.2` on PG `16.2`), `vector(384)` HNSW cosine search (`1 - cosine_distance`), Alembic `0001`–`0004` upgrade/downgrade | **Implemented & Tested Live (Local PostgreSQL)** | Verified with live `pgserver` + `asyncpg` in `test_migrations.py` and `test_phase6_pgvector_rag_and_api.py` |
| 800-row synthetic historical dataset (`is_synthetic=true`, zero PII), dry-run/rollback CSV import, idempotency, content-hash rebuilds | **Implemented & Tested Live + Unit** | Verified reproducibly in `test_historical_import_and_embeddings.py` and live PostgreSQL 800-row import test |
| RAG retrieval, cross-locality limitation framing, sensitive masking, prompt-injection sanitization, `AITriageService` role-gated evidence | **Implemented & Tested Live + Unit** | Verified in `test_rag_duplicate_and_incidents.py` and `test_phase6_pgvector_rag_and_api.py` (including student redaction) |
| Multi-signal duplicate detection & advisory-locked concurrent incident linking/unlinking preserving individual complaints | **Implemented & Tested Live + Unit** | Verified in `test_rag_duplicate_and_incidents.py` and concurrent API tests in `test_phase6_pgvector_rag_and_api.py` |
| FastAPI server liveness & readiness probes (`/health`, `/api/v1/health/ready`) | **Implemented & Tested Live** | Live `uvicorn app.main:app` process probed at `200 OK` |
| Embedding Inference Provider (`EmbeddingProvider`) & LLM Triage (`AIModelProvider`) | **Mocked Deterministically (Credential-Free)** | `MockEmbeddingProvider` (`EMBEDDING_PROVIDER=mock`) & `MockAIModelProvider` (`AI_PROVIDER=mock`); remote endpoints fail closed unless explicitly configured |
| HTTP `AuthVerifier` & Telegram Cloud Polling | **Mocked / Test Substitutes** | `StubAuthVerifier` in API integration tests; HTTP routes and `TelegramUpdateHandler` exercised without live external tokens |
| WhatsApp Cloud API, voice intake, XGBoost SLA prediction, automated closure/rejection/notifications, remote Langfuse cloud export, Web UI | **Deferred to Phase 7+** | Out of Phase 6 scope; preserved clean boundaries for subsequent phases |

---

## 10. Commands Executed, Quality Gates & Test Results

Executed after all final code, script, configuration, test, and documentation edits (`Python 3.11.18`, `PYTHONPATH=.venv\site-packages;.` inside `backend/`):

1. **Ruff Format Check (`python -m ruff format --check app tests alembic ../scripts`)**:
   - **Result:** Exit `0` — `155 files already formatted`.
2. **Ruff Lint (`python -m ruff check app tests alembic ../scripts`)**:
   - **Result:** Exit `0` — `All checks passed!`.
3. **Strict MyPy (`python -m mypy`)**:
   - **Result:** Exit `0` — `Success: no issues found in 154 source files`.
4. **Full Pytest Suite (`python -m pytest -v`)**:
   - **Result:** **`138 passed in 50.54s`** (`0` failed, `0` skipped).
   - Includes all Phase 1–5 regression tests (`131` tests) plus `7` new Phase 6 unit & integration tests:
     - `tests/unit/test_historical_import_and_embeddings.py::test_generated_synthetic_dataset_is_reproducible_pii_free_and_800_rows`
     - `tests/unit/test_historical_import_and_embeddings.py::test_historical_csv_validation_rollback_idempotency_and_strategy`
     - `tests/unit/test_historical_import_and_embeddings.py::test_embedding_service_errors_reuse_hash_change_and_model_rebuild`
     - `tests/unit/test_rag_duplicate_and_incidents.py::test_rag_retrieval_grounding_cross_locality_injection_and_sensitive_masking`
     - `tests/unit/test_rag_duplicate_and_incidents.py::test_duplicate_detection_outcomes_and_incident_invariants_scenarios`
     - `tests/integration/test_phase6_pgvector_rag_and_api.py::test_phase6_pgvector_800_import_rag_rbac_and_ai_triage`
     - `tests/integration/test_phase6_pgvector_rag_and_api.py::test_phase6_duplicate_detection_concurrent_incidents_and_preservation`
     - Plus extended Phase 6 schema/HNSW/`vector` extension assertions inside `tests/integration/test_migrations.py`.
5. **Live `uvicorn` Process Probe (`GET /health`, `GET /api/v1/health/ready`)**:
   - `GET /health` -> `200 OK` (`{"status":"ok","service":"HackFusion Grievance Redressal API","version":"0.1.0","environment":"development"}`)
   - `GET /api/v1/health/ready` -> `200 OK` (`{"status":"ok","checks":{"database":{"status":"ok"}},...}`)
6. **Secret & Hygiene Check**:
   - Verified zero committed `.env` secrets, private keys, API keys, or non-local credentials across repository files.
