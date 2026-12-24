# TakrarSetu OpenCode Multi-Agent Setup

> **Warning:** the script writes its own older copy of `AGENTS.md` and the agent files. Running it again replaces the district rules and the `0009` migration lock. It keeps a backup in `.opencode/backups/`. Compare with Git before you accept the result.

This directory contains `setup-hackfusion.ps1`, an idempotent Windows PowerShell 5.1+ bootstrap script that configures the governed OpenCode `1.19.6` multi-agent environment for TakrarSetu.

## What `setup-hackfusion.ps1` Does

1. Verifies it is running from the TakrarSetu Git repository root and checks `opencode --version`.
2. Performs fixed-path validation of required and optional repository directories (`backend/app`, `backend/alembic/versions`, `backend/tests`, `frontend/src`, `frontend/tests`, `scripts`, `reports`, `docker-compose.yml`, `.env.example`) and derives edit scopes only from verified paths.
3. Backs up any existing target files to `.opencode/backups/<timestamp>/` before replacing them, and prints a recovery command.
4. Generates 5 least-privilege specialist subagents in `.opencode/agent/` (`backend-engineer.md`, `frontend-engineer.md`, `database-engineer.md`, `qa-engineer.md`, `infrastructure-engineer.md`):
   - `bash` defaults to `ask` for all specialist agents so the user approves every shell command.
   - Both `read` and `edit` explicitly deny `*.env` and `*.env.*` (with `*.env.example` allowed where appropriate).
   - `database-engineer.md` explicitly denies edits to all 8 immutable migrations (`0001_initial_schema.py` through `0008_phase9_stage_c_hardening.py`) after the broader `backend/alembic/versions/**` allow rule.
5. Evaluates `.opencode/agent/security-reviewer.md` via `opencode debug agent security-reviewer` before deciding preservation; preserves it untouched only if all effective read-only permissions pass, otherwise backs it up first and hardens it (`read`, `glob`, `grep`, `list` only; all modification/execution/network/`lsp`/`external_directory` tools denied; `*.env` and `*.env.*` denied).
6. Generates root `AGENTS.md` with TakrarSetu architecture, security, migration, and governance rules.
7. Runs `opencode debug agent <name>` for all 6 agents, evaluates effective rule precedence from the returned JSON, and fails closed if any forbidden tool, missing required tool, or unexpected permission is detected.
8. Compares `git status --porcelain` in both directions and verifies SHA-256 hashes of pre-existing modified files before and after setup, without modifying application source code, running migrations, or committing to Git.

## How to Review & Run

1. Inspect `setup-hackfusion.ps1` before running.
2. From `C:\projects for github\HackFusion`, run:

```powershell
powershell -ExecutionPolicy Bypass -File .\setup-hackfusion.ps1
```

3. Review `git status` and the generated files in `.opencode/agent/` and `AGENTS.md`.
