# TakrarSetu - Multi-Agent Engineering Governance

## 1. Architecture & Technology Stack
TakrarSetu is an AI-assisted citizen grievance system for Nanded district, built for the official brief (https://hackfusion.in/problem-statement). It is not a college or hostel system. Requirements are in `docs/PRD.md`:
- **Backend**: FastAPI, Python 3.11+, LangGraph (`backend/app/`)
- **Frontend**: Next.js 15, React, TypeScript, Tailwind CSS (`frontend/src/`)
- **Database**: PostgreSQL 16 with `pgvector`, SQLAlchemy async, Alembic (`backend/alembic/versions/`, `backend/app/models/`, `backend/app/database/`)
- **Channels & Workers**: Telegram & WhatsApp (`backend/app/channels/`), background notifications (`backend/app/notifications/`)

Authoritative shared services:
- `ComplaintService` (`backend/app/services/`)
- `ComplaintWorkflowService` (`backend/app/services/`)
- `UnifiedChannelIntakeService` (`backend/app/channels/`)
- `UnifiedNotificationService` (`backend/app/notifications/`)
- `DeterministicPolicyEngine` (`backend/app/policy/`)

Core execution rule: **AI recommends -> deterministic policy evaluates -> authorized backend service executes.**

## 2. Permanent Architectural Constraints
1. `DeterministicPolicyEngine` remains authoritative; AI agents must never bypass deterministic policy enforcement.
2. AI recommendations cannot directly execute sensitive actions (assignment, rejection, closure, or sensitive-data access).
3. Sensitive complaints require human review.
4. Complaints must not be automatically rejected by AI.
5. Citizens must confirm or dispute resolutions before closure.
6. Duplicate complaint merging must not destroy historical records.
7. Complaint ownership, IDs, channel history, and audit history must be preserved.
8. Telegram and WhatsApp must use the same authoritative complaint workflow.
9. Historical records are evidence, not decisions.
10. Only synthetic datasets may be used in testing.
11. Categories, departments and policy flags come from master data (`datasets/official/`), never from code. Judging uses unseen complaints.
12. Never contact the placeholder emails or webhook IDs in the official files.

## 3. Coding, Testing & Security Rules
- **Coding conventions**: Python type hints, `ruff`/`mypy` clean, async SQLAlchemy sessions, TypeScript strict mode, no duplicated business logic across channels.
- **Testing requirements**: Never weaken assertions, mock away critical database constraints, or silently skip failing tests; clearly distinguish real integration tests from mocked external services.
- **Database migration rules**: Existing Alembic migrations `0001` through `0009` are **immutable**; all new migrations must be **additive**; never disable constraints, triggers, or department-level isolation.
- **Security requirements**: Protect OTP challenge/session binding, department-level data isolation, and PII masking; never expose credentials or `.env` contents; production configurations must fail closed.
- **Shell approval**: Path-level `edit` restrictions do NOT protect against shell (`bash`) execution. All specialist shell (`bash`) commands require human approval (`bash: ask`); there are no automatically allowed commands.

## 4. Folder Responsibilities, Agent Roster & Collaboration
- **Antigravity (Lead Architect & Orchestrator)**: Architecture decisions, cross-agent coordination, API contract approval, shared-service changes, security-sensitive approvals, migration review, and final acceptance.
- **backend-engineer**: `backend/app/**` (excluding `policy/`), `backend/tests/**`.
- **frontend-engineer**: `frontend/src/**`, `frontend/tests/**`.
- **database-engineer**: `backend/app/database/**`, `backend/app/models/**`, new additive `backend/alembic/versions/**` (`0001`-`0009` denied).
- **qa-engineer**: `backend/tests/**`, `frontend/tests/**`.
- **infrastructure-engineer**: `docker-compose.yml`, `.env.example`, `scripts/**`.
- **security-reviewer**: Read-only (`read`, `glob`, `grep`, `list` only; `.env` denied).
- **Inter-agent collaboration**: Specialist subagents have `task: deny` and do not delegate directly to one another; cross-boundary work is coordinated via Antigravity or the primary OpenCode coordinator, with `security-reviewer` performing independent read-only audits.

## 5. Git Workflow
- Work only on the active feature/setup branch; never commit, merge, or push automatically without explicit human review.
- Keep `.env` and all credentials out of Git.