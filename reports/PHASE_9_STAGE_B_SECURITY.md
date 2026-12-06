# Phase 9 — Stage B: Critical Security Remediation Report

**Date:** 2026-12-06  
**Status:** COMPLETE — Quality Gates Passed (`173 passed`, `0` failed, `0` skipped)  
**Scope:** Stage B1 (Secure Citizen Authentication) & Stage B2 (Sensitive Subcategory Policy Inheritance)

---

## 1. Stage B1 — Secure Citizen Authentication

### Defect Resolved
Previously, `POST /api/v1/auth/citizen/session` minted a citizen tracking JWT (`Role.STUDENT`) using only `(complaint_id, originating_channel, channel_user_ref)`, enabling arbitrary session takeover for any known complaint identifier or handle.

### Implemented Controls
1. **Single-Use Challenge Issuance ([`auth.py:179-265`](file:///c:/projects%20for%20github/HackFusion/backend/app/api/v1/auth.py#L179-L265)):**
   - Cryptographically random 6-digit OTP (`secrets.randbelow(900_000)`) generated per challenge.
   - Salted/challenge-scoped HMAC-SHA256 digest stored via `hash_verification_challenge` ([`security.py:343-346`](file:///c:/projects%20for%20github/HackFusion/backend/app/core/security.py#L343-L346)).
   - Persisted to PostgreSQL (`citizen_verification_challenges` in Alembic `0007_phase9_security`) **before** calling [`UnifiedNotificationService.dispatch_ephemeral_channel_message`](file:///c:/projects%20for%20github/HackFusion/backend/app/notifications/service.py#L441-L480) over the complaint's origin channel (`telegram` or `whatsapp`).
   - Database unavailability (`503 database_unavailable`) fails closed before any OTP message leaves the backend; unconfigured or failed channel delivery (`not outcome.accepted`) immediately invalidates the challenge row and fails closed (`503 citizen_challenge_delivery_unavailable`). `Channel.WEB` fails closed (`503 citizen_challenge_channel_unsupported`).
2. **Challenge Verification, Lockout & Replay Prevention ([`auth.py:268-374`](file:///c:/projects%20for%20github/HackFusion/backend/app/api/v1/auth.py#L268-L374), [`postgres_phase8_repository.py:775-963`](file:///c:/projects%20for%20github/HackFusion/backend/app/infrastructure/postgres_phase8_repository.py#L775-L963)):**
   - Constant-time checks via `hmac.compare_digest` (`channel_user_ref` and `verify_challenge_hash` at [`security.py:349-358`](file:///c:/projects%20for%20github/HackFusion/backend/app/core/security.py#L349-L358)).
   - Strict binding on `complaint_id`, `originating_channel`, `channel_user_ref`, expiration (`expires_at`), attempt limit (`citizen_challenge_max_attempts`), and atomic single-use `mark_consumed`.
   - Short-lived JWT includes `scoped_complaint_id`, `channel`, and `channel_user_ref`.
   - Immutable audit events (`citizen_challenge_issued`, `citizen_challenge_failed`, `citizen_session_verified`) persisted via `AuditSink` with masked actor IDs and zero exposed OTPs, digests, or JWTs.
   - Protected by `RateLimitMiddleware` auth rate bucket (`RATE_LIMIT_AUTH_REQUESTS_PER_MINUTE`).
   - Live channel delivery credentials (real Meta WABA, Telegram public HTTPS webhook) were not called in Stage B tests (`MOCKED_ONLY` channel transport in local validation).

---

## 2. Stage B2 — Sensitive Subcategory Policy Inheritance

### Defect Resolved
`ComplaintService.resolve_category` and `ComplaintService.create_complaint` dropped resolved `subcategory_code` values (`PolicyEvaluationInput.subcategory_code=None`), and non-sensitive parent rows or un-disambiguated subcategories bypassed sensitive / identity-hiding policy flags and allowed arbitrary alphabetical routing.

### Implemented Controls
1. **End-to-End Subcategory Propagation:** Added optional `subcategory_code` to [`CategoryOption`](file:///c:/projects%20for%20github/HackFusion/backend/app/models/complaint.py#L16-L45), [`ComplaintCreateRequest`](file:///c:/projects%20for%20github/HackFusion/backend/app/schemas/complaint.py#L13-L30), and [`UnifiedChannelIntakeService`](file:///c:/projects%20for%20github/HackFusion/backend/app/channels/intake_service.py#L48-L130); updated [`ComplaintService.resolve_category`](file:///c:/projects%20for%20github/HackFusion/backend/app/services/complaint_service.py#L144-L229) and [`ComplaintService.create_complaint`](file:///c:/projects%20for%20github/HackFusion/backend/app/services/complaint_service.py#L305-L390) to preserve single/explicit/unique-bare subcategories, fail closed on deactivated or ambiguous bare subcategory codes, and forward `subcategory_code` to `PolicyService.evaluate`.
2. **Conservative Multi-Subcategory Aggregation & Fail-Closed Routing:** Updated [`PolicyService.evaluate`](file:///c:/projects%20for%20github/HackFusion/backend/app/services/policy_service.py#L36-L190) (`_aggregate_subcategory_policy`, `_collect_multi_subcategory_mappings`) to aggregate sensitivity, identity-hiding, mandatory human review, and strict SLA across all active category rows (preventing a parent `None` row from hiding a sensitive subcategory), and added [`_has_ambiguous_department_mapping`](file:///c:/projects%20for%20github/HackFusion/backend/app/policy/engine.py#L346-L358) in [`DeterministicPolicyEngine.evaluate`](file:///c:/projects%20for%20github/HackFusion/backend/app/policy/engine.py#L28-L185) so competing primaries, priority ties, missing mappings, or conflicting multi-subcategory routes fail closed (`selected_department=None`, `requires_human_review=True`, `auto_resolution_allowed=False`).

---

## 3. Stage B Verification Results

| Command | Result |
|---|---|
| `& $py -m ruff format --check app tests alembic` | `216 files already formatted` (`exit 0`) |
| `& $py -m ruff check app tests alembic` | `All checks passed!` (`exit 0`) |
| `& $py -m mypy` | `Success: no issues found in 216 source files` (`exit 0`) |
| `& $py -m pytest -v` | **`173 passed in 118.81s (0:01:58)`** (`0` failed, `0` skipped — includes `test_phase9_stage_b_security.py`, `test_phase9_stage_b_postgres.py`, `test_phase9_security_hardening.py`, `test_phase9_acceptance_postgres.py`) |

Proceeding automatically to **Stage C**.
