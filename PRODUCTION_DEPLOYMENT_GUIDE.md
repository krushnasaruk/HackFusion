# TakrarSetu — Production Deployment Guide

## 1. Architecture & Process Topology

TakrarSetu consists of four cooperating runtime services:

1. **PostgreSQL 16 + `pgvector`:** Stores all operational tables, immutable `audit_logs` / `policy_decisions` tables, `vector(384)` HNSW embeddings, durable `worker_heartbeats`, and `citizen_verification_challenges`.
2. **Backend API (`backend/`, FastAPI + Uvicorn):** Runs `uvicorn app.main:app --host 0.0.0.0 --port 8000` (after `alembic upgrade head`). Exposes REST endpoints, webhooks, SSE (`/api/v1/events/stream`), and WebSockets (`/api/v1/ws/events`).
3. **Background Worker (`python -m app.worker`):** Executes periodic notification retry sweeps (`retry_pending_notifications`), SLA recommendation refreshes, optional Langfuse span flushes, and persists durable `worker_heartbeats` to PostgreSQL.
4. **Web Portal (`frontend/`, Next.js 15):** Serves the SSR/App Router UI (`npm run start`) communicating with the backend API via `NEXT_PUBLIC_API_BASE_URL`.

---

## 2. Hosting Compatibility Assessment (MilesWeb Shared Hosting vs. VPS / Managed Stack)

- **Shared cPanel Hosting (e.g., MilesWeb standard shared hosting): INCOMPATIBLE.** Shared PHP/Apache cPanel plans typically block persistent Python ASGI servers, WebSocket/SSE long-lived connections (`proxy_buffering`), background daemons (`app.worker`), PostgreSQL 16 + `pgvector` HNSW extensions, and multi-container orchestration.
- **Recommended Production Topology:**
  - **Database:** Managed PostgreSQL 16 with `pgvector` enabled (e.g., Supabase PostgreSQL with `DATABASE_SSL_MODE=require`, dedicated least-privilege application role + `REVOKE TRUNCATE` on `audit_logs` and `policy_decisions`).
  - **Compute (Option A — Single Container VPS):** Ubuntu 22.04/24.04 VPS running Docker Compose (`docker-compose.yml`) behind a TLS reverse proxy (Nginx or Caddy).
  - **Compute (Option B — Managed PaaS + Supabase):** Backend Web Service (`backend/Dockerfile`), Private Worker Service (`python -m app.worker` via `backend/Dockerfile`), and Frontend Web Service (`frontend/Dockerfile`) connected to Supabase PostgreSQL over TLS.
  - **Windows Development / Smart App Control Note:** On Windows workstations with Smart App Control (`VerifiedAndReputablePolicyState=1`), pin `uuid-utils==0.14.1` in the local `.venv` so `langchain_core` / `langsmith` native extensions pass Windows code-integrity validation. Linux containers (`python:3.11-slim` in `backend/Dockerfile`) do not hit Windows Smart App Control.

---

## 3. Production Environment Configuration Checklist

Use `.env.example` as the template and never commit populated `.env` files to Git.

| Variable | Production Requirement |
| :--- | :--- |
| `ENVIRONMENT` | `production` |
| `DEBUG` | `false` (enforced by `Settings` validator) |
| `PERSISTENCE_BACKEND` | `postgres` (validated by `Settings`) |
| `DATABASE_URL` | `postgresql+asyncpg://<app_user>:<strong_pw>@<host>:5432/<db>` |
| `DATABASE_SSL_MODE` | `require` or `verify-full` for remote/managed Postgres |
| `CORS_ALLOWED_ORIGINS` | JSON array of explicit `https://` frontend origins (no `*`, no `null`, no `http://`) |
| `AUTH_SIGNING_SECRET` | Random secret >= 32 chars (must differ from all webhook secrets) |
| `AUTH_DEMO_ACCOUNTS_ENABLED` | `false` (strictly enforced in `production`) |
| `AUTH_DEV_LOGIN_ENABLED` | `false` (strictly enforced outside development) |
| `POLICY_DEFAULT_HUMAN_REVIEW` | `true` (enforced in `production`) |
| `RATE_LIMIT_ENABLED` | `true` (enforced in `production`) |
| `TRUST_PROXY_HEADERS` | `true` only behind a reverse proxy with explicit `TRUSTED_PROXY_IPS` |
| `WHATSAPP_WEBHOOK_SIGNATURE_REQUIRED` | `true` (enforced in `production`) |
| `TELEGRAM_BOT_TOKEN` & `TELEGRAM_WEBHOOK_SECRET` | Independent secrets; webhook secret validated on `X-Telegram-Bot-Api-Secret-Token` |
| `PREDICTION_PINNED_MODEL_CHECKSUM` | `2441aabae68e80e135d378f3e19022f92820548b13c493e24e48808adc7537c8` (for shipped `sla-model-1.0.0`) |

---

## 4. First-Time Provisioning & Upgrade Sequence

1. **Provision Database & Extensions:** Ensure target PostgreSQL database exists with `vector` (`pgvector`) available and restricted application user privileges.
2. **Apply Schema Migrations:**
   ```bash
   cd backend
   alembic upgrade head
   ```
   Verify all `0001` through `0009_ai_observability_traces` revisions succeed before starting worker/API replicas.
3. **Load the District Data:** Run `.venv/bin/python ../scripts/load_official_data.py --dry-run` from `backend/`, then again without `--dry-run`. To use the API instead (`ADMIN` JWT, importer format), validate first via `POST /api/v1/admin/master-data/validate` (`dry_run=true`), then apply atomically via `POST /api/v1/admin/master-data/import`.
4. **Verify Health & Readiness:**
   - Liveness: `GET /health` -> `200 {"status": "ok"}`
   - Readiness: `GET /api/v1/health/ready` -> `200 {"status": "ok"}`
   - Operations (`SUPERVISOR` / `ADMIN` JWT): `GET /api/v1/ops/status` -> check `database_status == "ok"`, `readiness_warnings == []`, and `telemetry.worker_status == "healthy"`.

---

## 5. Reverse Proxy Requirements (Nginx / Caddy)

When placing Nginx in front of FastAPI (`:8000`) and Next.js (`:3000`):

- Set `X-Forwarded-For` cleanly from the proxy (`proxy_set_header X-Forwarded-For $remote_addr;`) and configure `TRUST_PROXY_HEADERS=true` + `TRUSTED_PROXY_IPS=["<proxy_ip>"]` so `RateLimitMiddleware` cannot be spoofed by arbitrary client headers.
- Disable response buffering for `/api/v1/events/stream` (`proxy_buffering off; proxy_cache off;`) and enable `Upgrade` / `Connection` WebSocket headers for `/api/v1/ws/events`.
- Terminate TLS 1.2+ at the edge; `RequestContextMiddleware` automatically sets `Strict-Transport-Security: max-age=31536000; includeSubDomains` when `ENVIRONMENT=production`.

---

## 6. Deployment Verification Status on This Host

- **Docker / Docker Compose CLI:** `not found` on the local Windows workstation (`docker --version` returned command not found). Container images (`backend/Dockerfile`, `frontend/Dockerfile`) and `docker-compose.yml` were hardened (non-root users `hackfusion` and `nextjs`, `HEALTHCHECK`, `no-new-privileges`, `pgdata` persistent volume) and inspected statically, **not built/executed on a live Docker daemon**.
- **Target Staging Gate:** Run `docker compose build && docker compose up -d` plus smoke checks against target staging VPS/PaaS before citizen launch.
