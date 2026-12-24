# TakrarSetu — Production Security Checklist

## 1. Authentication, Tokens & Channel Binding

- [x] **Fail-Closed Auth Verification:** Unauthenticated requests to protected routes return `401` with `WWW-Authenticate: Bearer`; invalid/missing `AUTH_SIGNING_SECRET` never allows bypass.
- [x] **Development Login Lockdown:** `ENVIRONMENT=production` rejects `AUTH_DEMO_ACCOUNTS_ENABLED=true` and `AUTH_DEV_LOGIN_ENABLED=true` at startup via `Settings` model validator (`backend/app/core/config.py`).
- [x] **JWT Hardening:** `verify_signed_token` rejects empty secrets, non-`JWT` `typ` headers, missing/expired `exp`, and `NaN`/`Infinity` JSON numeric constants (`backend/app/core/security.py`).
- [x] **Channel-Bound Single-Use Citizen OTP Auth:**
  - `POST /api/v1/auth/citizen/challenge` dispatches a 6-digit OTP via `secrets.randbelow` over `Telegram` or `WhatsApp` only (never returns plaintext OTP in HTTP JSON; fails closed with `503` for `Web` channel).
  - Challenges are stored as salted HMAC-SHA256 digests (`citizen_verification_challenges.code_hash`), invalidated on re-issue, locked out after `CITIZEN_CHALLENGE_MAX_ATTEMPTS`, expired after `CITIZEN_CHALLENGE_TTL_SECONDS`, and atomically consumed once (`mark_consumed`).
  - Citizen JWTs carry `scoped_complaint_id`, preventing access to sibling grievances even by the same channel user.
- [x] **Stream Ticket Exchange (No JWT in Query Strings):** Frontend `EventSource` and WebSockets exchange JWTs via `POST /api/v1/realtime/ticket` for single-use 60s opaque tickets (`?ticket=...`).

## 2. Authorization, Department Scoping & Data Redaction

- [x] **Role + Department Isolation:** Both `Role.OFFICER` and `Role.SUPERVISOR` with `department_code` are restricted across `/staff/complaints`, `/complaints/{id}/*`, `/incidents`, `/recommendations`, and `/historical/compare`.
- [x] **Subcategory Conservative Policy Aggregation:** When `subcategory_code` is omitted during evaluation, `PolicyService.evaluate` aggregates conservative flags (`any(is_sensitive)`, `any(requires_identity_hiding)`, `any(requires_human_review)`, `all(auto_resolution_allowed)`, `min(default_sla_days)`) across active subcategories so sensitive categories cannot be downgraded.
- [x] **Confidential Reporter Masking & Sensitive Redaction:**
  - `StaffComplaintDetailResponse.from_detail` masks `requested_by_actor_id` in `policy_decisions` when `identity_hiding_required=true`.
  - `HistoricalCaseResponse`, `HistoricalRetrievalService.retrieve_evidence`, and `compare_with_case` redact sensitive historical narratives and resolution summaries regardless of `sensitive_mode` flag.
  - Sensitive notifications withhold raw complaint descriptions and identities (`is_sensitive_redacted=true`).
  - `staff_only` communications (`internal_note`, `escalation_note`) are excluded from citizen endpoints and protected by DB check constraints.

## 3. Transport, Edge & Input Hardening

- [x] **HTTP Security Headers:** Backend `RequestContextMiddleware` (`backend/app/core/middleware.py`) and Next.js `next.config.ts` emit `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, `Content-Security-Policy`, `Cache-Control: no-store` on sensitive API paths, and `Strict-Transport-Security` in `production`.
- [x] **CORS & WebSocket Origin Validation:** `ENVIRONMENT=production` requires explicit `https://` origins (disallows `*` and `"null"`); `/api/v1/ws/events` rejects disallowed or missing `Origin` headers with close code `1008`.
- [x] **Rate-Limit Proxy Spoofing Defense:** `RateLimitMiddleware` ignores `X-Forwarded-For` unless `TRUST_PROXY_HEADERS=true` and the peer IP is in `TRUSTED_PROXY_IPS`. `/api/v1/health` and `/api/v1/health/ready` remain exempt.
- [x] **CSV Formula & Size Guards:** Master-data CSV parser rejects leading `=`, `+`, `@`, `\t`, `\r`, and non-numeric `-` cells (`csv_importer.py`), with request body string caps (`max_length=25_000_000`).
- [x] **SQL LIKE Wildcard Escaping:** Search filter escapes `\`, `%`, and `_` in `PostgreSQLComplaintRepository.list_filtered`.
- [x] **Model Artifact Checksum Pinning:** `ModelArtifactRegistry` supports `PREDICTION_PINNED_MODEL_CHECKSUM` verified prior to `joblib.load`.

## 4. Webhook, Secret & Audit Immutability Controls

- [x] **Fail-Closed Webhooks:** Telegram verifies `X-Telegram-Bot-Api-Secret-Token` with `hmac.compare_digest`, caps request bytes (`TELEGRAM_WEBHOOK_MAX_BYTES`), handles boolean `update_id` / malformed JSON without 500s, and deduplicates updates in `webhook_events`. WhatsApp verifies `X-Hub-Signature-256` HMAC-SHA256 (`whatsapp_webhook_signature_required=true` mandatory in prod) and enforces replay age window in production.
- [x] **Secret Scrubbing:** `scrub_secret_patterns` redacts Telegram `bot<id>:<secret>` URLs, `Bearer <JWT>` tokens, and PostgreSQL DSN credentials; `_sanitize_audit_metadata` recursively strips nested sensitive keys across both PostgreSQL and InMemory audit sinks.
- [x] **Database Audit Immutability (Operational DBA Action Required):**
  - Migrations install `BEFORE UPDATE OR DELETE` row triggers (`trg_audit_logs_immutable`, `trg_policy_decisions_immutable`) preserving legitimate test teardown `TRUNCATE`.
  - **Mandatory Production DBA Control:** Execute the following on production PostgreSQL after creating the non-superuser runtime role (`hackfusion_app`):
    ```sql
    REVOKE TRUNCATE, UPDATE, DELETE ON TABLE audit_logs, policy_decisions FROM PUBLIC;
    REVOKE TRUNCATE, UPDATE, DELETE ON TABLE audit_logs, policy_decisions FROM hackfusion_app;
    ```

## 5. Pending External Staging Verifications

- [ ] Provision production PostgreSQL non-superuser role with `REVOKE TRUNCATE` above.
- [ ] Run container image vulnerability scan and live TLS + proxy `X-Forwarded-For` smoke test on target host.
- [ ] Register live Telegram/WhatsApp webhooks only after HTTPS endpoint provisioning and user sign-off.
