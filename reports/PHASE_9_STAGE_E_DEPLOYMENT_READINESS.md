# HackFusion Phase 9 — Stage E Docker & Deployment Readiness Report

**Generated:** 2026-12-06  
**Status:** COMPLETE (`CONFIG_VERIFIED_LOCALLY` / `CONTAINER_BUILD_NOT_RUN_DOCKER_ABSENT`)

---

## 1. Deployment Artifacts Hardened

| Artifact | Change Applied | Purpose |
|---|---|---|
| `backend/requirements.txt` & `backend/pyproject.toml` | Pinned `uvicorn[standard]>=0.30.0,<1.0.0` | Guarantees WebSocket (`websockets`) & production HTTP parser (`httptools`) support for `/api/v1/ws/events` inside containers. |
| `docker-compose.yml` | Added dedicated `worker` service `healthcheck` probing `worker_heartbeats` recency (`<= 120s`) and forwarded `AUTH_SIGNING_SECRET`, `AI_*`, `WHATSAPP_*`, and `TELEGRAM_WEBHOOK_SECRET` env vars. | Prevents `worker` container from inheriting the `:8000` API HTTP healthcheck and failing permanently; aligns worker runtime secrets with backend. |
| `frontend/Dockerfile` | Copied `next.config.ts` into the `runner` stage (`COPY --from=builder /app/next.config.ts ./next.config.ts`). | Ensures `next start` serves production HTTP security headers (CSP, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy`) inside Docker. |
| `scripts/benchmark_phase9.py` | Replaced hardcoded Windows `.venv/pgserver/.../*.exe` paths with portable `_discover_pg_bin_dir()` + `_pg_tool()`. | Makes backup/restore & latency benchmarks portable across Linux containers, CI, and Windows hosts. |

---

## 2. Verification & Environment Limitations

- **Frontend Production Build (`npm run build`):** Executed and passed (`11/11` routes compiled).
- **Backend Dependency & Syntax Checks:** `scripts/benchmark_phase9.py` formatted & linted cleanly (`ruff`); Alembic upgrade/downgrade and `pg_dump`/`pg_restore` verified locally against PostgreSQL 16.2 (`pgvector/pgvector:pg16` compatible).
- **Docker Build / `docker compose up` Live Execution:** **NOT RUN** on this Windows host because `docker` and `docker compose` CLI binaries are not installed locally (`NOT_RUN_DOCKER_ABSENT`). Live container image builds and multi-container healthcheck verification must run in a Docker-enabled host or CI runner before production rollout.

---

## 3. Hosting Architecture Readiness Assessment (MilesWeb Shared Hosting vs Linux VPS)

- **Shared Hosting (`NOT SUITABLE`):** Standard shared cPanel/PHP hosting cannot run persistent FastAPI/Uvicorn async ASGI workers, background `app.worker` loops, `pgvector` PostgreSQL 16 extensions, or stateful SSE/WebSocket connections reliably.
- **Recommended Target (Linux VPS / Managed Container Host with Reverse Proxy TLS):**
  1. Provision PostgreSQL 16 + `pgvector` (or run `pgvector/pgvector:pg16` with persistent volume).
  2. Set `ENVIRONMENT=production`, `PERSISTENCE_BACKEND=postgres`, strong `AUTH_SIGNING_SECRET` (`>= 32` chars), HTTPS `CORS_ALLOWED_ORIGINS`, `TRUST_PROXY_HEADERS=true`, and `TRUSTED_PROXY_IPS` matching the reverse proxy (Nginx/Caddy/Cloudflare).
  3. Build `frontend` with `NEXT_PUBLIC_API_BASE_URL=https://<your-domain>/api/v1` (not localhost) before `docker compose up -d`.
  4. Put HTTPS TLS termination in front of `:3000` (frontend) and `:8000` (backend `/api/v1/*`, `/ws/*`), and register Telegram/WhatsApp webhooks only against the TLS domain.
