# HackFusion Phase 9 — Stage B Report: Critical Security Remediation

**Status:** COMPLETE — Ready for Review (Halted before Stage C pending explicit approval)  
**Scope Executed:** Stage B Task 1 (Secure Citizen Authentication) & Task 2 (Sensitive Subcategory Policy Inheritance)  
**Quality Gates:** `ruff format --check` (`216 files`), `ruff check` (`All checks passed!`), `mypy` (`216 source files`), `pytest -v` (`173 passed`, `0` failed, `0` skipped)

---

## 1. Executive Summary

Stage B resolved both Critical vulnerabilities identified in [`PHASE_9_AUDIT_REPORT.md`](file:///c:/projects%20for%20github/HackFusion/PHASE_9_AUDIT_REPORT.md) without redesigning HackFusion's architecture or breaking any Phase 1–8 workflow:

1. **Task 1 — Secure Citizen Authentication:** Citizens cannot authenticate using only `complaint_id` and `channel_user_ref`. Verification uses cryptographically random 6-digit single-use OTP challenges hashed with HMAC-SHA256, persisted in PostgreSQL (`citizen_verification_challenges` via Alembic `0007_phase9_security`), delivered strictly out-of-band through the complaint's verified origin transport (`telegram` or `whatsapp`), protected by short expiry, brute-force attempt lockout, auth-endpoint rate limiting, atomic single-use consumption (`mark_consumed`), strict complaint/channel binding (`scoped_complaint_id`), and persist-before-send fail-closed handling so database outages (`503 database_unavailable`) never dispatch phantom OTPs and missing delivery transports (`503`) never leave active challenges.
2. **Task 2 — Sensitive Subcategory Policy Inheritance:** Fixed [`ComplaintService.resolve_category`](file:///c:/projects%20for%20github/HackFusion/backend/app/services/complaint_service.py) and [`ComplaintService.create_complaint`](file:///c:/projects%20for%20github/HackFusion/backend/app/services/complaint_service.py), [`PolicyService.evaluate`](file:///c:/projects%20for%20github/HackFusion/backend/app/services/policy_service.py), and [`DeterministicPolicyEngine.evaluate`](file:///c:/projects%20for%20github/HackFusion/backend/app/policy/engine.py) so resolved subcategories reach deterministic policy evaluation and immutable audit logs, sensitive & identity-hiding flags cannot be bypassed (even when parent rows exist alongside sensitive subcategories), and missing or ambiguous category/department mappings fail closed to human review without crashing or allowing unsafe automation.

---

## 2. Detailed Remediation & Root Causes

### 2.1 Task 1 — Citizen Authentication & Verification Challenges

- **Challenge Persistence & Ordering ([`auth.py`](file:///c:/projects%20for%20github/HackFusion/backend/app/api/v1/auth.py#L216-L265)):**
  - Updated `POST /api/v1/auth/citizen/challenge` to invalidate prior active challenges (`invalidate_active_for_subject`) and persist the HMAC-hashed challenge (`create`) **before** calling [`UnifiedNotificationService.dispatch_ephemeral_channel_message`](file:///c:/projects%20for%20github/HackFusion/backend/app/notifications/service.py#L441-L480).
  - If challenge repository persistence fails (`ServiceUnavailableError` / `database_unavailable`), the request fails closed immediately with HTTP `503` without sending any OTP message over external channels or logging secrets/OTPs.
  - If channel transport delivery fails or is unconfigured (`not outcome.accepted`, e.g. `TelegramNotificationSender(dispatcher=None)` or `WhatsAppNotificationSender(transport=None)`), the route immediately invalidates the unconsumed challenge row and returns HTTP `503` (`code="citizen_challenge_delivery_unavailable"`).
  - `Channel.WEB` fails closed before challenge creation with HTTP `503` (`code="citizen_challenge_channel_unsupported"`).
- **PostgreSQL Persistence ([`0007_phase9_security_hardening.py`](file:///c:/projects%20for%20github/HackFusion/backend/alembic/versions/0007_phase9_security_hardening.py#L25-L73), [`postgres_phase8_repository.py`](file:///c:/projects%20for%20github/HackFusion/backend/app/infrastructure/postgres_phase8_repository.py#L775-L963)):**
  - `citizen_verification_challenges` stores salted/scoped `code_hash` (`char_length >= 32`), `attempt_count >= 0`, `max_attempts >= 1`, `expires_at`, `consumed_at`, `invalidated_at`, and `FK complaints(complaint_id) ON DELETE CASCADE`.
  - `increment_failed_attempt` atomically increments `attempt_count` and sets `invalidated_at` when `attempt_count >= max_attempts`.
  - `mark_consumed` atomically updates `consumed_at` only while `consumed_at IS NULL AND invalidated_at IS NULL AND expires_at >= ts`, returning `None` on replay, expiry, or lockout.
- **Channel & Complaint Scoping + Rate Limiting:**
  - Issued JWT includes `scoped_complaint_id`, `channel`, and `channel_user_ref`, preventing cross-complaint or cross-user access (`403 authorization_denied`).
  - Citizen auth routes are covered by auth-bucket rate limiting (`RATE_LIMIT_AUTH_REQUESTS_PER_MINUTE`, HTTP `429` `rate_limit_exceeded`).

### 2.2 Task 2 — Sensitive Subcategory Policy Inheritance & Ambiguous Mapping Guards

- **Preserving Resolved Subcategory Context:**
  - Added optional `subcategory_code: str | None = None` to [`CategoryOption`](file:///c:/projects%20for%20github/HackFusion/backend/app/models/complaint.py#L16-L45), [`ComplaintCreateRequest`](file:///c:/projects%20for%20github/HackFusion/backend/app/schemas/complaint.py#L13-L30), and [`UnifiedChannelIntakeService`](file:///c:/projects%20for%20github/HackFusion/backend/app/channels/intake_service.py#L48-L130) (default `None` to preserve all existing Phase 1–8 channel & HTTP contracts).
  - Updated [`ComplaintService.resolve_category`](file:///c:/projects%20for%20github/HackFusion/backend/app/services/complaint_service.py#L127-L229) to:
    1. Match explicit `(category_code, subcategory_code)` via active master data when `subcategory_code` is provided.
    2. Propagate the exact `subcategory_code` when a category has one active subcategory row (instead of dropping it to `None`), or leave `None` when a category has zero subcategories or multiple active subcategories.
    3. Resolve unique bare `subcategory_code` submissions (e.g. `harassment_single`) to `(parent_category_code, subcategory_code)`, while failing closed (`None` -> `ValidationAppError`) if the bare subcategory code is inactive or ambiguous across multiple parent categories.
    4. Reject explicitly deactivated master categories instead of falling back to legacy temporary categories.
  - Updated [`ComplaintService.create_complaint`](file:///c:/projects%20for%20github/HackFusion/backend/app/services/complaint_service.py#L305-L390) to pass `subcategory_code=category.subcategory_code` into `PolicyEvaluationInput`.
- **Conservative Multi-Subcategory Inheritance & Ambiguous Routing Guards:**
  - Updated [`PolicyService.evaluate`](file:///c:/projects%20for%20github/HackFusion/backend/app/services/policy_service.py#L36-L190) (`_aggregate_subcategory_policy` and `_collect_multi_subcategory_mappings`):
    - When `subcategory_code is None`, always inspects all active rows sharing `category_code` rather than allowing an unscoped non-sensitive parent row `(category_code, None)` to mask sensitive subcategories.
    - Across multi-row categories (`len(active_rows) > 1`), applies strict conservative posture: `is_sensitive = any(...)`, `requires_identity_hiding = any(...)`, `requires_human_review = True`, `auto_resolution_allowed = False`, `default_sla_days = min(...)`, and flags `ambiguous_routing=True` if active rows target conflicting top departments or omit mappings inconsistently.
  - Updated [`DeterministicPolicyEngine.evaluate`](file:///c:/projects%20for%20github/HackFusion/backend/app/policy/engine.py#L28-L185) and [`_has_ambiguous_department_mapping`](file:///c:/projects%20for%20github/HackFusion/backend/app/policy/engine.py#L346-L358):
    - Detects multiple `is_primary=True` mappings, tied highest-priority non-primary mappings, and multi-subcategory routing conflicts.
    - Fails closed on ambiguous or missing mappings: keeps `department_candidates` for human review, sets `selected_department = None`, enforces `requires_human_review = True` and `auto_resolution_allowed = False`, and places `AUTO_ROUTE_DEPARTMENT`, `ALLOW_AUTO_RESOLUTION`, `AUTO_CLOSE_COMPLAINT`, and `AUTO_REJECT_COMPLAINT` into `blocked_actions`.

---

## 3. Files Modified & Created in Stage B

| File | Change Summary |
|---|---|
| [`backend/app/api/v1/auth.py`](file:///c:/projects%20for%20github/HackFusion/backend/app/api/v1/auth.py) | Persist-before-dispatch challenge handling and automatic invalidation on delivery failure |
| [`backend/app/models/complaint.py`](file:///c:/projects%20for%20github/HackFusion/backend/app/models/complaint.py) | Added validated optional `subcategory_code` field to `CategoryOption` |
| [`backend/app/schemas/complaint.py`](file:///c:/projects%20for%20github/HackFusion/backend/app/schemas/complaint.py) | Added optional `subcategory_code` field to `ComplaintCreateRequest` |
| [`backend/app/channels/intake_service.py`](file:///c:/projects%20for%20github/HackFusion/backend/app/channels/intake_service.py) | Forwarded optional `subcategory_code` through unified channel intake |
| [`backend/app/services/complaint_service.py`](file:///c:/projects%20for%20github/HackFusion/backend/app/services/complaint_service.py) | Fixed `resolve_category` and `create_complaint` to resolve & pass exact `subcategory_code` cleanly |
| [`backend/app/services/policy_service.py`](file:///c:/projects%20for%20github/HackFusion/backend/app/services/policy_service.py) | Fixed conservative aggregation across all active category rows and multi-subcategory routing conflict detection |
| [`backend/app/policy/engine.py`](file:///c:/projects%20for%20github/HackFusion/backend/app/policy/engine.py) | Added `_has_ambiguous_department_mapping` and fail-closed `ambiguous_routing` handling |
| [`backend/tests/unit/test_phase9_stage_b_security.py`](file:///c:/projects%20for%20github/HackFusion/backend/tests/unit/test_phase9_stage_b_security.py) | Comprehensive unit/HTTP tests covering all Task 1 (9 cases) and Task 2 (7 cases) requirements |
| [`backend/tests/integration/test_phase9_stage_b_postgres.py`](file:///c:/projects%20for%20github/HackFusion/backend/tests/integration/test_phase9_stage_b_postgres.py) | Live PostgreSQL 16 integration tests for `PostgreSQLCitizenChallengeRepository` and subcategory policy persistence |

---

## 4. Test & Quality Gate Verification

All verification gates were executed after the final code and test edits:

| Check / Command | Scope | Result |
|---|---|---|
| `ruff format --check app tests alembic` | 216 backend Python files | `216 files already formatted` |
| `ruff check app tests alembic` | 216 backend Python files | `All checks passed!` |
| `mypy` (`strict=True`) | 216 backend source files | `Success: no issues found in 216 source files` |
| `pytest -v` | Full Phases 1–9 backend suite (Unit + Live PostgreSQL Integration) | **`173 passed in 155.05s (0:02:35)`** (`0` failed, `0` skipped) |

### Task 1 & Task 2 Explicit Test Matrix Verified

- **Task 1 Tests ([`test_phase9_stage_b_security.py`](file:///c:/projects%20for%20github/HackFusion/backend/tests/unit/test_phase9_stage_b_security.py), [`test_phase9_stage_b_postgres.py`](file:///c:/projects%20for%20github/HackFusion/backend/tests/integration/test_phase9_stage_b_postgres.py)):**
  - Valid verification (Telegram & WhatsApp OTP out-of-band delivery -> single-use scoped Bearer JWT).
  - Invalid verification (wrong OTP -> `401`, increments attempts).
  - Expired verification (past TTL -> `401`).
  - Replayed verification (second redeem & invalidated older challenge -> `401` across memory & live PostgreSQL).
  - Brute-force attempt limits (`citizen_challenge_max_attempts` lockout invalidates challenge -> `401` even with correct OTP).
  - Rate limiting on `/api/v1/auth/citizen/challenge` and `/citizen/session` (`429 rate_limit_exceeded`).
  - Cross-user verification & cross-complaint token isolation (`401` / `403`, `/citizen/complaints` strict scoping).
  - Wrong channel verification (`telegram` complaint challenged/redeemed as `whatsapp` -> `401`).
  - Database failure (`503 database_unavailable`, zero phantom OTP dispatch, zero secret/OTP leaks in response or logs).
  - Missing verification delivery capability (`web` -> `503 citizen_challenge_channel_unsupported`; unconfigured Telegram `dispatcher=None` and WhatsApp `transport=None` -> `503 citizen_challenge_delivery_unavailable`, no active challenge left).
- **Task 2 Tests ([`test_phase9_stage_b_security.py`](file:///c:/projects%20for%20github/HackFusion/backend/tests/unit/test_phase9_stage_b_security.py), [`test_phase9_stage_b_postgres.py`](file:///c:/projects%20for%20github/HackFusion/backend/tests/integration/test_phase9_stage_b_postgres.py)):**
  - Category with no subcategories (`subcategory_code=None`).
  - Category with one subcategory (subcategory resolved cleanly and propagated to `PolicyService`, `PolicyDecision`, and `audit_logs`, plus bare subcategory resolution).
  - Category with multiple subcategories (explicit subcategory selects exact policy/dept; omitted subcategory or mixed parent+subcategory row conservatively aggregates sensitive/hiding flags).
  - Sensitive subcategories (`sensitive=True`, `requires_human_review=True`, `auto_resolution_allowed=False`, `AWAITING_REVIEW`).
  - Identity-hiding subcategories (`identity_hiding_required=True`, `MASK_IDENTITY`, 2-char preview masking, masked audit actor ID, staff workflow `masked_reporter_ref`).
  - Missing category/department mappings (complaint saved safely in `AWAITING_REVIEW`, `assigned_department_code=None`, `AUTO_ROUTE_DEPARTMENT` blocked).
  - Ambiguous category/department mappings (equal-priority ties, conflicting multi-subcategory routes, and ambiguous bare subcategory codes fail closed without crashes or unsafe automation).

---

## 5. Remaining Limitations & Operational Notes

1. **Web Channel Citizen Login:** Citizen self-service OTP challenges remain intentionally blocked (`503 citizen_challenge_channel_unsupported`) for `originating_channel="web"` until an authenticated web/email/institutional SSO provider is configured; citizens who submit on `web` continue using staff-assisted lookup or future institutional SSO rather than guessable complaint-ID sessions.
2. **Channel Bot Subcategory Picker:** Guided Telegram/WhatsApp `/new` menus still present distinct parent `CategoryOption` items via `list_categories()`, so submissions against multi-subcategory categories without specifying a subcategory safely fall back to conservative sensitivity aggregation and mandatory human review (`AWAITING_REVIEW`).
3. **Stage Scope Boundary:** Stage C and external Telegram webhook registration/deployment were intentionally NOT executed per Phase 9 stage-gate controls. No real citizen data or real secrets were exposed in source, tests, or logs, and `.env` remains untracked.

**Next Gate:** Awaiting explicit human approval before proceeding beyond Stage B.
