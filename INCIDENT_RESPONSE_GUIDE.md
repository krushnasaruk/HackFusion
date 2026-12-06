# HackFusion — Incident Response Guide

## 1. Severity Classification & Immediate Containment Priorities

| Severity | Examples | Initial Response SLA |
| :--- | :--- | :--- |
| **SEV-1 (Critical Security / Safety)** | Exposed `TELEGRAM_BOT_TOKEN`, `AUTH_SIGNING_SECRET`, `DATABASE_URL`, Meta `WHATSAPP_APP_SECRET`; unauthorized sensitive grievance leak; DB immutability breach | Immediate (< 15 min) |
| **SEV-2 (Service Outage / Channel Disruption)** | PostgreSQL unreachable (`503 /api/v1/health/ready`), Telegram/WhatsApp webhook failures, worker stopped (`worker_status != healthy`) | < 30 min |
| **SEV-3 (Degraded AI / Notification Backlog)** | External LLM timeouts (manual category fallback active), notification retry queue growing (`failed_notifications_persisted > 0`) | < 2 hours |

**Non-Negotiable Containment Rule:** Never relax `PolicyService` human-review gates, enable `AUTH_DEMO_ACCOUNTS_ENABLED` in production, or bypass webhook signature verification to mitigate an outage.

---

## 2. Runbook A: Suspected Secret / Bot Token Exposure

### Telegram `TELEGRAM_BOT_TOKEN` Exposure
1. Immediately revoke and regenerate the token via Telegram `@BotFather` (`/revoke`).
2. Update `TELEGRAM_BOT_TOKEN` in the deployment secret store / gitignored `.env`.
3. Rotate `TELEGRAM_WEBHOOK_SECRET` simultaneously with a new `secrets.token_urlsafe(36)` value and re-run `setWebhook`.
4. Check `git log -S` / server logs (note: `scrub_secret_patterns` masks `bot<id>:<secret>` tokens in application logs) to confirm blast radius.

### `AUTH_SIGNING_SECRET` Exposure
1. Generate a new secret (`python -c "import secrets; print(secrets.token_urlsafe(48))"`).
2. Update `AUTH_SIGNING_SECRET` and restart backend API instances — all previously issued staff and citizen JWTs and pending `citizen_verification_challenges` hashes are invalidated immediately.
3. Instruct staff to re-authenticate via configured SSO provider; citizens must request fresh OTP challenges.

### Meta WhatsApp `WHATSAPP_APP_SECRET` / `WHATSAPP_ACCESS_TOKEN` Exposure
1. Revoke the Meta System User token in Meta Business Manager and reset App Secret if compromised.
2. Rotate `WHATSAPP_APP_SECRET` & `WHATSAPP_ACCESS_TOKEN` in environment secrets and restart API + `python -m app.worker`.

---

## 3. Runbook B: PostgreSQL Connectivity Outage (`503` Readiness)

1. Confirm symptom: `GET /health` returns `200`, while `GET /api/v1/health/ready` returns `503` with `{"code": "service_unavailable", "details": {"checks": {"database": {"status": "unhealthy"}}}}` (DSNs and credentials are never included in HTTP output).
2. Inspect managed Postgres / Docker `postgres` container health, TLS certificate validity (`DATABASE_SSL_MODE`), and connection saturation (`DATABASE_POOL_SIZE` / `DATABASE_MAX_OVERFLOW`).
3. Verify no long-running locks are blocking pool checkouts. Note: HackFusion `pg_advisory_xact_lock` locks automatically release on transaction commit/rollback/disconnect.
4. If database host recovery fails, follow `BACKUP_AND_RESTORE_GUIDE.md` to restore onto a healthy PostgreSQL 16 + `pgvector` node.

---

## 4. Runbook C: Background Worker Stall or Notification Retry Backlog

1. Check `GET /api/v1/ops/status` (requires `SUPERVISOR` or `ADMIN` JWT):
   - Inspect `telemetry.worker_status`, `telemetry.worker_last_heartbeat`, `failed_notifications_persisted`, and `failed_webhooks_persisted`.
2. Restart `python -m app.worker` (worker handles `SIGINT`/`SIGTERM` gracefully and updates `worker_heartbeats` on each sweep).
3. Failed notifications with `attempt_count < max_attempts` (`3`) are automatically retried cleanly with existing idempotency keys; permanently failed records remain auditable in `notifications`.

---

## 5. Runbook D: Webhook Replay, Flood, or Malformed Payload Attack

1. Verify `RATE_LIMIT_ENABLED=true`, `TRUST_PROXY_HEADERS` matches edge proxy topology, and `TELEGRAM_WEBHOOK_MAX_BYTES` (`262144` default) is enforced.
2. Confirm HTTP `401` (`invalid_webhook_secret` / invalid `X-Hub-Signature-256`) and HTTP `422` (`webhook_payload_too_large` / `invalid_telegram_update`) are dropping unauthorized/malformed requests before handler business logic.
3. Do **not** disable `WHATSAPP_WEBHOOK_SIGNATURE_REQUIRED` or blank out `TELEGRAM_WEBHOOK_SECRET`.

---

## 6. Runbook E: External LLM or ML Model Integrity Alert

- **LLM Failure / Timeout:** `AITriageService` automatically falls back to deterministic manual category selection while preserving draft state; investigate external API quota/latency without blocking citizen complaint submission.
- **ML Checksum Mismatch (`prediction_model_checksum_mismatch`):** Verify `backend/app/prediction/artifacts/<version>/model_bundle.joblib` SHA-256 against `manifest.json` and `PREDICTION_PINNED_MODEL_CHECKSUM`. Do **not** unpin checksums until verifying artifact provenance.
