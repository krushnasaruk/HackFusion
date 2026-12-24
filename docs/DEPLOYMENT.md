# TakrarSetu — Complete Deployment, Docker, & Operations Runbook

## 1. Architecture Components

TakrarSetu consists of four deployable services:
1. **PostgreSQL 16 + `pgvector`:** Stores complaints, sessions, immutable `audit_logs` (`trg_audit_logs_immutable` & `trg_audit_logs_no_truncate`), immutable `policy_decisions`, `vector(384)` HNSW embeddings, SLA predictions, notifications, and worker heartbeats.
2. **FastAPI Backend (`backend/`):** Python 3.11+ ASGI (`uvicorn[standard]`), `asyncpg` pool, XGBoost/scikit-learn runtime, Telegram/WhatsApp webhooks, SSE & WebSocket realtime streams.
3. **Background Worker (`python -m app.worker`):** Retries due notifications with exponential backoff (`next_retry_at`) and `FOR UPDATE SKIP LOCKED`, refreshes proactive SLA recommendations, and persists `worker_heartbeats`.
4. **Next.js Frontend (`frontend/`):** Next.js 15 TypeScript + Tailwind web portal (`/login`, `/track/*`, `/dashboard/*`).

---

## 2. Local Development Startup Commands

### Backend (Windows PowerShell)
```powershell
cd backend
$env:PYTHONPATH=".venv\site-packages;."
$env:ENVIRONMENT="development"
$env:PERSISTENCE_BACKEND="memory" # or "postgres" with DATABASE_URL configured
& "$env:APPDATA\uv\python\cpython-3.11.18-windows-x86_64-none\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

### Worker (Optional in Local Dev)
```powershell
cd backend
$env:PYTHONPATH=".venv\site-packages;."
& "$env:APPDATA\uv\python\cpython-3.11.18-windows-x86_64-none\python.exe" -m app.worker
```

### Channel Simulator (Telegram & WhatsApp Local Demo)
```powershell
$env:PYTHONPATH="backend\.venv\site-packages;backend"
& "$env:APPDATA\uv\python\cpython-3.11.18-windows-x86_64-none\python.exe" scripts/simulate_channels.py
```

### Frontend
```powershell
cd frontend
$env:NEXT_PUBLIC_API_BASE_URL="http://127.0.0.1:8000/api/v1"
npm run dev
```

---

## 3. Docker Desktop (Windows) & Docker Compose Startup Guide

### Installing Docker Desktop on Windows
1. Enable WSL 2 (`wsl --install` in an elevated PowerShell).
2. Download and install **Docker Desktop for Windows** from Docker's official installer and reboot if prompted.
3. Verify installation in PowerShell:
   ```powershell
   docker --version
   docker compose version
   ```

### Running TakrarSetu with Docker Compose
1. Copy `.env.example` to `.env` and set strong values (`POSTGRES_PASSWORD`, `AUTH_SIGNING_SECRET` >= 32 chars).
2. Build and start all 4 services:
   ```powershell
   docker compose build
   docker compose up -d
   ```
3. Check service health & logs:
   ```powershell
   docker compose ps
   docker compose logs -f backend worker frontend postgres
   ```
4. Shut down cleanly:
   ```powershell
   docker compose down
   ```
   *(Add `-v` only when intentionally wiping the `pgdata` volume.)*

---

## 4. Environment Variable Reference

| Variable | Default / Example | Required in Production | Purpose |
|---|---|---|---|
| `ENVIRONMENT` | `development` / `production` | Yes | Enables strict fail-closed production validators & HSTS |
| `PERSISTENCE_BACKEND` | `postgres` | Yes (`postgres`) | Storage engine (`memory` forbidden in production) |
| `DATABASE_URL` | `postgresql+asyncpg://...` | Yes | Async PostgreSQL connection DSN |
| `AUTH_SIGNING_SECRET` | `>=32-char random` | Yes | HMAC-SHA256 JWT & citizen OTP challenge signing secret |
| `AUTH_DEMO_ACCOUNTS_ENABLED` | `false` | Must be `false` | Disables seeded demo credentials in production |
| `AUTH_DEV_LOGIN_ENABLED` | `false` | Must be `false` | Sign-in without a password, for development only. Refused in staging too |
| `CORS_ALLOWED_ORIGINS` | `["https://app.domain"]` | Yes (`https://`) | Allowed browser & WebSocket `Origin` list |
| `TRUST_PROXY_HEADERS` / `TRUSTED_PROXY_IPS` | `true` / `["127.0.0.1"]` | Behind reverse proxy | Right-to-left `X-Forwarded-For` client IP resolution |
| `AI_PROVIDER` / `AI_API_KEY` / `AI_BASE_URL` | `mock` or `openai_compatible` | Needed for real use; `mock` matches keywords only | LLM for triage. `docker-compose.yml` passes the key and URL only to `worker`; add them to `backend` too |
| `EMBEDDING_PROVIDER` / `EMBEDDING_MODEL` | `mock` or `openai_compatible` | Optional (`mock` fallback) | Vector embedding endpoint (`384` dims schema) |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_WEBHOOK_SECRET` | Secret values | When live TG enabled | Bot API & `X-Telegram-Bot-Api-Secret-Token` check |
| `WHATSAPP_PROVIDER` / `WHATSAPP_*` | `mock` / `cloud_api` | When live WA enabled | Meta Graph API credentials & `X-Hub-Signature-256` verification |
| `LANGFUSE_ENABLED` / `LANGFUSE_HOST` / `LANGFUSE_*_KEY` | `false` | Optional | Sanitized trace export flushed on shutdown |
| `NEXT_PUBLIC_API_BASE_URL` | `/api/v1` (prod build arg) | Yes (non-localhost) | Frontend API base URL injected at `next build` |

---

## 5. Database Migration & Backup/Restore Guide

### Alembic Migrations (`backend/`)
```bash
alembic upgrade head
alembic current
```

### Backup & Restore (PostgreSQL 16 + `pgvector`)
```bash
# Custom-format dump (run from host/container with pg_dump 16)
pg_dump --format=custom --no-owner --no-privileges "$DATABASE_URL" -f hackfusion_backup.dump

# Restore cleanly into target PostgreSQL database
pg_restore --clean --if-exists --no-owner --no-privileges -d "$DATABASE_URL" hackfusion_backup.dump
```
Automated verification benchmark: `python scripts/benchmark_phase9.py`.

---

### Load the District Data

```bash
cd backend
.venv/bin/python ../scripts/load_official_data.py --dry-run   # checks every row, writes nothing
.venv/bin/python ../scripts/load_official_data.py             # 20 departments, 30 categories, 800 past cases
```

Running it again updates the same rows. Use `--data-dir` and `--source-version` for a new set of files with the same columns.

### Chat Channels

WhatsApp will replace Telegram. Both use the same intake service. Neither is registered with a live provider yet.

**Telegram without a public address (local demo):** set `TELEGRAM_BOT_TOKEN`, then run `python -m app.channels.telegram.polling` from `backend/`. Do not use polling and a webhook at the same time.

**Telegram with a public HTTPS address:** set `TELEGRAM_BOT_TOKEN` and a random `TELEGRAM_WEBHOOK_SECRET`, then call `setWebhook` on the Bot API with:

- `url`: `https://<host>/api/v1/channels/telegram/webhook`
- `secret_token`: the value of `TELEGRAM_WEBHOOK_SECRET`
- `allowed_updates`: `["message","callback_query"]`

**WhatsApp:** set `WHATSAPP_ENABLED=true`, `WHATSAPP_PROVIDER=cloud_api` and the Meta credentials, then register `https://<host>/api/v1/channels/whatsapp/webhook` in the Meta app. Signature checks must stay on.

---

## 6. Linux VPS & Reverse Proxy TLS Architecture

### Hosting Evaluation: MilesWeb Shared Hosting vs Linux VPS
- **Shared Hosting (NOT SUITABLE):** Shared cPanel hosting restricts persistent Uvicorn ASGI processes, `python -m app.worker` daemons, `pgvector` C extensions, XGBoost native libraries, and long-lived SSE/WebSocket streams.
- **Recommended Target (Linux VPS / Managed Container Host):** Ubuntu 24.04 LTS VPS (2+ vCPU, 4+ GB RAM) running Docker Compose + Nginx/Caddy TLS termination.

### Nginx Reverse Proxy Snippet (TLS + SSE + WebSocket)
```nginx
server {
    listen 443 ssl http2;
    server_name app.example.com;

    location /api/v1/events/stream {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_buffering off;
        proxy_read_timeout 3600s;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }

    location /api/v1/ws/events {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }

    location /api/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
    }

    location / {
        proxy_pass http://127.0.0.1:3000;
        proxy_set_header Host $host;
    }
}
```

---

## 7. Production Configuration Guardrails & Troubleshooting

`ENVIRONMENT=production` fails closed on startup if `DEBUG=true`, `CORS_ALLOWED_ORIGINS` includes `*` or non-HTTPS origins, `PERSISTENCE_BACKEND=memory`, `POLICY_DEFAULT_HUMAN_REVIEW=false`, `AUTH_DEMO_ACCOUNTS_ENABLED=true`, `AUTH_DEV_LOGIN_ENABLED=true`, `WHATSAPP_WEBHOOK_SIGNATURE_REQUIRED=false`, `RATE_LIMIT_ENABLED=false`, or `AUTH_SIGNING_SECRET` < 32 chars.

- **`/api/v1/health/ready` returns 503:** Verify PostgreSQL is reachable and `alembic upgrade head` completed.
- **Worker shows `stale` in `/api/v1/ops/status`:** Check `docker compose logs worker` and verify `DATABASE_URL` matches `backend`.
- **Frontend API calls fail with CORS or wrong host:** Rebuild `frontend` with `NEXT_PUBLIC_API_BASE_URL=https://app.example.com/api/v1` and add `https://app.example.com` to `CORS_ALLOWED_ORIGINS`.
