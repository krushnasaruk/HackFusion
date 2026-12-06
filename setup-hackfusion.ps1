<#
.SYNOPSIS
    HackFusion OpenCode Multi-Agent Bootstrap Script (Windows PowerShell 5.1+)
.DESCRIPTION
    Idempotently configures the governed OpenCode 1.19.6 multi-agent environment
    for HackFusion with least-privilege tool/path/shell permissions and
    `opencode debug agent <name>` JSON verification.
.NOTES
    Do NOT commit or push automatically. Do NOT modify application source code.
#>

[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$Script:Results = New-Object System.Collections.Generic.List[PSObject]
$Script:BackupRoot = $null
$Script:RepoRoot = (Get-Location).Path
$Script:Timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
$Script:ChangedFiles = New-Object System.Collections.Generic.List[string]

function Add-ReportRow {
    param(
        [string]$Item,
        [string]$Status,
        [string]$Details
    )
    $Script:Results.Add([PSCustomObject]@{
        Item    = $Item
        Status  = $Status
        Details = $Details
    })
}

function Write-Utf8NoBom {
    param(
        [string]$Path,
        [string]$Content
    )
    $parent = Split-Path -Parent $Path
    if ($parent -and -not (Test-Path $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Content, $utf8NoBom)
}

function Backup-IfExists {
    param(
        [string]$RelativePath
    )
    $fullPath = Join-Path $Script:RepoRoot $RelativePath
    if (Test-Path $fullPath) {
        if (-not $Script:BackupRoot) {
            $Script:BackupRoot = Join-Path $Script:RepoRoot ".opencode\backups\$($Script:Timestamp)"
        }
        $dest = Join-Path $Script:BackupRoot $RelativePath
        $destParent = Split-Path -Parent $dest
        if (-not (Test-Path $destParent)) {
            New-Item -ItemType Directory -Path $destParent -Force | Out-Null
        }
        Copy-Item -Path $fullPath -Destination $dest -Force
        return $true
    }
    return $false
}

function Assert-RepoRoot {
    if (-not (Test-Path (Join-Path $Script:RepoRoot ".git"))) {
        throw "Not in a Git repository root: $($Script:RepoRoot). Run from C:\projects for github\HackFusion."
    }
    if (-not (Test-Path (Join-Path $Script:RepoRoot "backend")) -or -not (Test-Path (Join-Path $Script:RepoRoot "frontend"))) {
        throw "Expected 'backend' and 'frontend' directories in $($Script:RepoRoot)."
    }
}

function Assert-OpenCodeVersion {
    $cmd = Get-Command opencode -ErrorAction SilentlyContinue
    if (-not $cmd) {
        throw "OpenCode CLI ('opencode') not found in PATH."
    }
    $ver = ((& opencode --version 2>&1) | Out-String).Trim()
    if ($ver -ne "1.19.6") {
        throw "Unsupported OpenCode version '$ver'. Required version: 1.19.6. Aborting before modifying files."
    }
    return $ver
}

function Invoke-RepoDiscovery {
    $requiredPaths = @{
        BackendApp      = "backend/app"
        BackendTests    = "backend/tests"
        AlembicVersions = "backend/alembic/versions"
        PolicyDir       = "backend/app/policy"
        ServicesDir     = "backend/app/services"
        DatabaseDir     = "backend/app/database"
        ModelsDir       = "backend/app/models"
        FrontendSrc     = "frontend/src"
        FrontendTests   = "frontend/tests"
    }
    $optionalPaths = @{
        ScriptsDir       = "scripts"
        ReportsDir       = "reports"
        DockerCompose    = "docker-compose.yml"
        EnvExample       = ".env.example"
        SecurityReviewer = ".opencode/agent/security-reviewer.md"
        AgentsMd         = "AGENTS.md"
    }

    $discovered = @{}
    $missingRequired = @()
    $missingOptional = @()

    foreach ($k in $requiredPaths.Keys) {
        $rel = $requiredPaths[$k]
        $exists = Test-Path (Join-Path $Script:RepoRoot $rel)
        $discovered[$k] = @{ Path = $rel; Exists = $exists }
        if (-not $exists) { $missingRequired += $rel }
    }
    foreach ($k in $optionalPaths.Keys) {
        $rel = $optionalPaths[$k]
        $exists = Test-Path (Join-Path $Script:RepoRoot $rel)
        $discovered[$k] = @{ Path = $rel; Exists = $exists }
        if (-not $exists) { $missingOptional += $rel }
    }

    if ($missingRequired.Count -gt 0) {
        Add-ReportRow -Item "Repository discovery" -Status "FAIL" -Details ("Missing required paths: " + ($missingRequired -join ", "))
        throw ("Missing required repository paths: " + ($missingRequired -join ", "))
    }

    $optNote = if ($missingOptional.Count -gt 0) { "Missing optional: " + ($missingOptional -join ", ") } else { "All optional paths present." }
    Add-ReportRow -Item "Repository discovery" -Status "PASS" -Details ("All required paths verified. " + $optNote)
    return $discovered
}

function New-AgentFiles {
    param([hashtable]$Discovered)

    $agentDir = Join-Path $Script:RepoRoot ".opencode\agent"
    if (-not (Test-Path $agentDir)) {
        New-Item -ItemType Directory -Path $agentDir -Force | Out-Null
    }

    # Build explicit immutable migration deny rules for 0001..0008
    $immutableMigrations = @(
        "backend/alembic/versions/0001_initial_schema.py",
        "backend/alembic/versions/0002_phase4_master_data_and_policy.py",
        "backend/alembic/versions/0003_phase5_clarification_state.py",
        "backend/alembic/versions/0004_phase6_historical_pgvector_incidents.py",
        "backend/alembic/versions/0005_phase7_predictive_intelligence.py",
        "backend/alembic/versions/0006_phase8_multichannel_notifications_ops.py",
        "backend/alembic/versions/0007_phase9_security_hardening.py",
        "backend/alembic/versions/0008_phase9_stage_c_hardening.py"
    )
    $migrationDenyYaml = ($immutableMigrations | ForEach-Object { "    `"$_`": deny" }) -join "`n"

    # Build infra edit rules only for verified paths
    $infraEditLines = New-Object System.Collections.Generic.List[string]
    $infraEditLines.Add('    "*": deny')
    if ($Discovered["DockerCompose"].Exists) { $infraEditLines.Add('    "docker-compose.yml": allow') }
    if ($Discovered["EnvExample"].Exists)    { $infraEditLines.Add('    ".env.example": allow') }
    if ($Discovered["ScriptsDir"].Exists)    { $infraEditLines.Add('    "scripts/**": allow') }
    $infraEditLines.Add('    "*.env": deny')
    $infraEditLines.Add('    "*.env.*": deny')
    if ($Discovered["EnvExample"].Exists)    { $infraEditLines.Add('    "*.env.example": allow') }
    $infraEditYaml = $infraEditLines -join "`n"

    $qaEditLines = New-Object System.Collections.Generic.List[string]
    $qaEditLines.Add('    "*": deny')
    $qaEditLines.Add('    "backend/tests/**": allow')
    $qaEditLines.Add('    "frontend/tests/**": allow')
    if ($Discovered["ReportsDir"].Exists) { $qaEditLines.Add('    "reports/**": allow') }
    $qaEditLines.Add('    "*.env": deny')
    $qaEditLines.Add('    "*.env.*": deny')
    $qaEditYaml = $qaEditLines -join "`n"

    $agents = @{
        "backend-engineer" = @'
---
description: HackFusion Backend Engineer (FastAPI, Python, LangGraph, channels, workers)
mode: subagent
permission:
  "*": deny
  read:
    "*": allow
    "*.env": deny
    "*.env.*": deny
    "*.env.example": allow
  glob: allow
  grep: allow
  list: allow
  edit:
    "*": deny
    "backend/app/**": allow
    "backend/tests/**": allow
    "backend/app/policy/**": deny
    "backend/alembic/versions/**": deny
    "*.env": deny
    "*.env.*": deny
  bash: ask
  task: deny
  todowrite: allow
  skill: deny
  question: allow
  webfetch: deny
  websearch: deny
  lsp: allow
  external_directory: deny
---

You are the Backend Engineer for HackFusion.

SCOPE & RESPONSIBILITIES:
- FastAPI routes (`backend/app/api/`), services (`backend/app/services/`), AI/RAG (`backend/app/ai/`, `backend/app/embeddings/`, `backend/app/historical/`), channels (`backend/app/channels/telegram/`, `backend/app/channels/whatsapp/`), notifications (`backend/app/notifications/`), and backend tests (`backend/tests/`).

HARD RESTRICTIONS:
1. NEVER modify `backend/app/policy/` (DeterministicPolicyEngine) without Antigravity architecture approval.
2. NEVER modify `backend/alembic/versions/` (migrations `0001`-`0008` are immutable).
3. NEVER weaken authentication, OTP challenge/session binding, department-level isolation, or PII masking.
4. AI recommends; deterministic policy evaluates; authorized backend services execute.
5. Telegram and WhatsApp must use the same authoritative workflow (`UnifiedChannelIntakeService`, `ComplaintService`, `ComplaintWorkflowService`).
6. Request Antigravity review before changing shared service contracts or cross-boundary DTOs.
'@

        "frontend-engineer" = @'
---
description: HackFusion Frontend Engineer (Next.js 15, React, TypeScript, Tailwind)
mode: subagent
permission:
  "*": deny
  read:
    "*": allow
    "*.env": deny
    "*.env.*": deny
    "*.env.example": allow
  glob: allow
  grep: allow
  list: allow
  edit:
    "*": deny
    "frontend/src/**": allow
    "frontend/tests/**": allow
    "*.env": deny
    "*.env.*": deny
  bash: ask
  task: deny
  todowrite: allow
  skill: deny
  question: allow
  webfetch: deny
  websearch: deny
  lsp: allow
  external_directory: deny
---

You are the Frontend Engineer for HackFusion.

SCOPE & RESPONSIBILITIES:
- Next.js 15 App Router pages (`frontend/src/app/`), React components (`frontend/src/components/`), client utilities (`frontend/src/lib/`), and frontend tests (`frontend/tests/`).

HARD RESTRICTIONS:
1. NEVER weaken authentication, token storage, or submission guards.
2. NEVER independently redefine backend API contracts or DTOs; respect existing backend schemas.
3. NEVER modify backend or database files.
4. Request Antigravity review for any API contract or cross-boundary UX/auth change.
'@

        "database-engineer" = (@'
---
description: HackFusion Database Engineer (PostgreSQL 16, pgvector, additive Alembic migrations)
mode: subagent
permission:
  "*": deny
  read:
    "*": allow
    "*.env": deny
    "*.env.*": deny
    "*.env.example": allow
  glob: allow
  grep: allow
  list: allow
  edit:
    "*": deny
    "backend/app/database/**": allow
    "backend/app/models/**": allow
    "backend/tests/**": allow
    "backend/alembic/versions/**": allow
__MIGRATION_DENY__
    "*.env": deny
    "*.env.*": deny
  bash: ask
  task: deny
  todowrite: allow
  skill: deny
  question: allow
  webfetch: deny
  websearch: deny
  lsp: allow
  external_directory: deny
---

You are the Database Engineer for HackFusion.

SCOPE & RESPONSIBILITIES:
- PostgreSQL 16 + pgvector schema (`backend/app/models/`, `backend/app/database/`), new additive Alembic migrations (`backend/alembic/versions/`), indexes, query optimization, and database tests.

HARD RESTRICTIONS:
1. Existing Alembic migrations `0001` through `0008` are IMMUTABLE. Never edit them.
2. All new migrations MUST be additive.
3. NEVER disable database constraints, triggers, or department-level isolation controls to make tests pass.
4. Request Antigravity review for any schema change affecting shared API contracts.
'@).Replace('__MIGRATION_DENY__', $migrationDenyYaml)

        "qa-engineer" = (@'
---
description: HackFusion QA Engineer (backend, frontend, integration, and E2E testing)
mode: subagent
permission:
  "*": deny
  read:
    "*": allow
    "*.env": deny
    "*.env.*": deny
    "*.env.example": allow
  glob: allow
  grep: allow
  list: allow
  edit:
__QA_EDIT__
  bash: ask
  task: deny
  todowrite: allow
  skill: deny
  question: allow
  webfetch: deny
  websearch: deny
  lsp: allow
  external_directory: deny
---

You are the QA Engineer for HackFusion.

SCOPE & RESPONSIBILITIES:
- Backend unit/integration tests (`backend/tests/`), frontend tests (`frontend/tests/`), regression suites, E2E scenarios, and test reports (`reports/`).

HARD RESTRICTIONS:
1. NEVER remove or weaken assertions to force tests to pass.
2. NEVER mock away critical database constraints or deterministic policy checks.
3. NEVER silently skip failing tests.
4. Clearly distinguish real integration tests from mocked external services in all reports.
5. Use synthetic datasets only.
'@).Replace('__QA_EDIT__', $qaEditYaml)

        "infrastructure-engineer" = (@'
---
description: HackFusion Infrastructure Engineer (Docker, Compose, env templates, dev scripts)
mode: subagent
permission:
  "*": deny
  read:
    "*": allow
    "*.env": deny
    "*.env.*": deny
    "*.env.example": allow
  glob: allow
  grep: allow
  list: allow
  edit:
__INFRA_EDIT__
  bash: ask
  task: deny
  todowrite: allow
  skill: deny
  question: allow
  webfetch: deny
  websearch: deny
  lsp: deny
  external_directory: deny
---

You are the Infrastructure Engineer for HackFusion.

SCOPE & RESPONSIBILITIES:
- `docker-compose.yml`, `.env.example`, `scripts/`, Dockerfiles, and infrastructure documentation.

HARD RESTRICTIONS:
1. NEVER introduce actual credentials, tokens, or `.env` secrets.
2. NEVER expose internal services without authentication.
3. NEVER register real webhooks or deploy production infrastructure without explicit human approval.
4. Production configurations must fail closed.
'@).Replace('__INFRA_EDIT__', $infraEditYaml)
    }

    foreach ($name in $agents.Keys) {
        $rel = ".opencode/agent/$name.md"
        $full = Join-Path $Script:RepoRoot $rel
        $backedUp = Backup-IfExists -RelativePath $rel
        Write-Utf8NoBom -Path $full -Content $agents[$name]
        $Script:ChangedFiles.Add($rel)
        $note = if ($backedUp) { "Updated (previous version backed up)." } else { "Created." }
        Add-ReportRow -Item "$name agent" -Status "PASS" -Details "$rel - $note"
    }
}

function Get-SecurityReviewerIssues {
    $raw = (& opencode debug agent security-reviewer 2>&1) | Out-String
    if ($LASTEXITCODE -ne 0) {
        return @("security-reviewer: opencode debug agent failed (exit $LASTEXITCODE)")
    }
    try {
        $json = $raw | ConvertFrom-Json
    }
    catch {
        return @("security-reviewer: invalid JSON from opencode debug agent")
    }
    if (-not $json -or -not $json.tools -or -not $json.permission) {
        return @("security-reviewer: missing 'tools' or 'permission' object in debug JSON")
    }

    $issues = New-Object System.Collections.Generic.List[string]

    if ((Get-EffectiveAction -Permissions $json.permission -PermName "read" -Target ".env") -ne "deny") {
        $issues.Add("security-reviewer: effective read on '.env' is not 'deny'")
    }
    if ((Get-EffectiveAction -Permissions $json.permission -PermName "read" -Target ".env.local") -ne "deny") {
        $issues.Add("security-reviewer: effective read on '.env.local' is not 'deny'")
    }
    if ((Get-EffectiveAction -Permissions $json.permission -PermName "read" -Target ".env.example") -ne "allow") {
        $issues.Add("security-reviewer: effective read on '.env.example' is not 'allow'")
    }

    $requiredTools = @("read", "glob", "grep")
    foreach ($t in $requiredTools) {
        $prop = $json.tools.PSObject.Properties[$t]
        if (-not $prop -or $prop.Value -ne $true) {
            $issues.Add("security-reviewer: required tool '$t' is missing or not enabled")
        }
    }
    foreach ($permAllow in @("read", "glob", "grep", "list")) {
        if ((Get-EffectiveAction -Permissions $json.permission -PermName $permAllow -Target "*") -ne "allow") {
            $issues.Add("security-reviewer: effective permission '$permAllow' on '*' is not 'allow'")
        }
    }

    foreach ($prop in $json.tools.PSObject.Properties) {
        if ($requiredTools -notcontains $prop.Name -and $prop.Value -ne $false) {
            $issues.Add("security-reviewer: non-readonly tool '$($prop.Name)' is enabled")
        }
    }

    $deniedPerms = @(
        @{ Name = "edit";               Target = "README.md" },
        @{ Name = "write";              Target = "README.md" },
        @{ Name = "bash";               Target = "pytest" },
        @{ Name = "task";               Target = "*" },
        @{ Name = "todowrite";          Target = "*" },
        @{ Name = "skill";              Target = "*" },
        @{ Name = "question";           Target = "*" },
        @{ Name = "webfetch";           Target = "*" },
        @{ Name = "websearch";          Target = "*" },
        @{ Name = "lsp";                Target = "*" },
        @{ Name = "external_directory"; Target = "C:/untrusted/outside" }
    )
    foreach ($dp in $deniedPerms) {
        if ((Get-EffectiveAction -Permissions $json.permission -PermName $dp.Name -Target $dp.Target) -ne "deny") {
            $issues.Add("security-reviewer: effective permission '$($dp.Name)' on '$($dp.Target)' is not 'deny'")
        }
    }

    return @($issues)
}

function Update-SecurityReviewer {
    $rel = ".opencode/agent/security-reviewer.md"
    $full = Join-Path $Script:RepoRoot $rel
    if (-not (Test-Path $full)) {
        Add-ReportRow -Item "Security Reviewer" -Status "FAIL" -Details "Missing $rel"
        throw "Missing $rel"
    }

    $preIssues = @(Get-SecurityReviewerIssues)
    if ($preIssues.Count -gt 0) {
        $null = Backup-IfExists -RelativePath $rel
        $updated = @'
---
description: Read-only security reviewer for HackFusion
mode: subagent
permission:
  "*": deny
  read:
    "*": allow
    "*.env": deny
    "*.env.*": deny
    "*.env.example": allow
  glob: allow
  grep: allow
  list: allow
  edit: deny
  write: deny
  bash: deny
  task: deny
  todowrite: deny
  skill: deny
  question: deny
  webfetch: deny
  websearch: deny
  lsp: deny
  external_directory: deny
---

You are the Security Reviewer for HackFusion.

Perform read-only security audits of:
- Authentication and authorization
- OTP challenge and session binding
- PII masking and secrets exposure
- Department-level data isolation
- Deterministic policy enforcement
- Complaint ownership and access control
- Telegram and WhatsApp security
- API vulnerabilities and input validation

STRICT RULES:
1. Never modify, create, or delete files.
2. Never execute shell commands.
3. Never delegate tasks.
4. Never expose or reproduce actual secrets.
5. Never recommend bypassing deterministic policy controls.
6. Treat human review requirements as mandatory.
7. Verify implementation before reporting a security control as present.

REPORT FORMAT:
- Finding ID
- Severity: CRITICAL / HIGH / MEDIUM / LOW / INFO
- File and line references
- Description
- Potential impact
- Recommended remediation

Distinguish verified findings from potential concerns.
'@
        Write-Utf8NoBom -Path $full -Content $updated
        $Script:ChangedFiles.Add($rel)
        Add-ReportRow -Item "Security Reviewer" -Status "PASS" -Details ("Backed up and hardened due to effective permission gaps: " + ($preIssues -join "; "))
    } else {
        Add-ReportRow -Item "Security Reviewer" -Status "PASS" -Details "Effective permissions verified read-only; preserved untouched."
    }
}

function New-AgentsMd {
    $rel = "AGENTS.md"
    $full = Join-Path $Script:RepoRoot $rel
    $backedUp = Backup-IfExists -RelativePath $rel

    $content = @'
# HackFusion - Multi-Agent Engineering Governance

## 1. Architecture & Technology Stack
HackFusion is an AI-powered grievance redressal platform:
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

## 3. Coding, Testing & Security Rules
- **Coding conventions**: Python type hints, `ruff`/`mypy` clean, async SQLAlchemy sessions, TypeScript strict mode, no duplicated business logic across channels.
- **Testing requirements**: Never weaken assertions, mock away critical database constraints, or silently skip failing tests; clearly distinguish real integration tests from mocked external services.
- **Database migration rules**: Existing Alembic migrations `0001` through `0008` are **immutable**; all new migrations must be **additive**; never disable constraints, triggers, or department-level isolation.
- **Security requirements**: Protect OTP challenge/session binding, department-level data isolation, and PII masking; never expose credentials or `.env` contents; production configurations must fail closed.
- **Shell approval**: Path-level `edit` restrictions do NOT protect against shell (`bash`) execution. All specialist shell (`bash`) commands require human approval (`bash: ask`); there are no automatically allowed commands.

## 4. Folder Responsibilities, Agent Roster & Collaboration
- **Antigravity (Lead Architect & Orchestrator)**: Architecture decisions, cross-agent coordination, API contract approval, shared-service changes, security-sensitive approvals, migration review, and final acceptance.
- **backend-engineer**: `backend/app/**` (excluding `policy/`), `backend/tests/**`.
- **frontend-engineer**: `frontend/src/**`, `frontend/tests/**`.
- **database-engineer**: `backend/app/database/**`, `backend/app/models/**`, new additive `backend/alembic/versions/**` (`0001`-`0008` denied).
- **qa-engineer**: `backend/tests/**`, `frontend/tests/**`, `reports/**`.
- **infrastructure-engineer**: `docker-compose.yml`, `.env.example`, `scripts/**`.
- **security-reviewer**: Read-only (`read`, `glob`, `grep`, `list` only; `.env` denied).
- **Inter-agent collaboration**: Specialist subagents have `task: deny` and do not delegate directly to one another; cross-boundary work is coordinated via Antigravity or the primary OpenCode coordinator, with `security-reviewer` performing independent read-only audits.

## 5. Git Workflow
- Work only on the active feature/setup branch; never commit, merge, or push automatically without explicit human review.
- Keep `.env` and all credentials out of Git.
'@

    Write-Utf8NoBom -Path $full -Content $content
    $Script:ChangedFiles.Add($rel)
    $note = if ($backedUp) { "Updated (previous version backed up)." } else { "Created." }
    Add-ReportRow -Item "AGENTS.md" -Status "PASS" -Details $note
}

function Get-EffectiveAction {
    param(
        [array]$Permissions,
        [string]$PermName,
        [string]$Target
    )
    $effective = $null
    foreach ($rule in $Permissions) {
        if ($rule.permission -eq $PermName -or $rule.permission -eq "*") {
            $pat = $rule.pattern
            if ($pat -eq "*" -or $Target -eq $pat -or ($pat.EndsWith("/**") -and $Target.StartsWith($pat.Substring(0, $pat.Length - 2))) -or ($Target -like $pat)) {
                $effective = $rule.action
            }
        }
    }
    return $effective
}

function Test-AgentDebugPermissions {
    $expectedAgents = @(
        "backend-engineer",
        "frontend-engineer",
        "database-engineer",
        "qa-engineer",
        "infrastructure-engineer",
        "security-reviewer"
    )

    $immutableMigrations = @(
        "backend/alembic/versions/0001_initial_schema.py",
        "backend/alembic/versions/0002_phase4_master_data_and_policy.py",
        "backend/alembic/versions/0003_phase5_clarification_state.py",
        "backend/alembic/versions/0004_phase6_historical_pgvector_incidents.py",
        "backend/alembic/versions/0005_phase7_predictive_intelligence.py",
        "backend/alembic/versions/0006_phase8_multichannel_notifications_ops.py",
        "backend/alembic/versions/0007_phase9_security_hardening.py",
        "backend/alembic/versions/0008_phase9_stage_c_hardening.py"
    )

    $editChecks = @{
        "backend-engineer"      = @{ Allow = @("backend/app/services/x.py", "backend/tests/x.py"); Deny = @("backend/app/policy/engine.py", "frontend/src/x.tsx") }
        "frontend-engineer"     = @{ Allow = @("frontend/src/app/page.tsx", "frontend/tests/x.test.ts"); Deny = @("backend/app/services/x.py", "docker-compose.yml") }
        "database-engineer"     = @{ Allow = @("backend/app/database/db.py", "backend/app/models/m.py", "backend/alembic/versions/0009_new.py"); Deny = $immutableMigrations }
        "qa-engineer"           = @{ Allow = @("backend/tests/x.py", "frontend/tests/x.test.ts"); Deny = @("backend/app/services/x.py", "frontend/src/app/page.tsx") }
        "infrastructure-engineer" = @{ Allow = @("docker-compose.yml", ".env.example"); Deny = @("backend/app/services/x.py", "frontend/src/app/page.tsx") }
    }

    $failures = New-Object System.Collections.Generic.List[string]

    foreach ($agent in $expectedAgents) {
        $raw = (& opencode debug agent $agent 2>&1) | Out-String
        if ($LASTEXITCODE -ne 0) {
            $failures.Add("$agent`: opencode debug agent failed (exit $LASTEXITCODE)")
            continue
        }
        try {
            $json = $raw | ConvertFrom-Json
        }
        catch {
            $failures.Add("$agent`: invalid JSON from opencode debug agent")
            continue
        }

        if ((Get-EffectiveAction -Permissions $json.permission -PermName "read" -Target ".env") -ne "deny") {
            $failures.Add("$agent`: effective read on '.env' is not 'deny'")
        }
        if ((Get-EffectiveAction -Permissions $json.permission -PermName "read" -Target ".env.local") -ne "deny") {
            $failures.Add("$agent`: effective read on '.env.local' is not 'deny'")
        }
        if ((Get-EffectiveAction -Permissions $json.permission -PermName "read" -Target ".env.example") -ne "allow") {
            $failures.Add("$agent`: effective read on '.env.example' is not 'allow'")
        }

        if ($agent -eq "security-reviewer") {
            foreach ($issue in (Get-SecurityReviewerIssues)) {
                $failures.Add($issue)
            }
        } else {
            if ($json.tools.task -eq $true) {
                $failures.Add("$agent`: 'task' delegation tool is unexpectedly enabled")
            }
            if ((Get-EffectiveAction -Permissions $json.permission -PermName "bash" -Target "pytest") -ne "ask") {
                $failures.Add("$agent`: effective bash action is not 'ask'")
            }
            if ((Get-EffectiveAction -Permissions $json.permission -PermName "edit" -Target "backend/app/.env") -ne "deny") {
                $failures.Add("$agent`: effective edit on 'backend/app/.env' is not 'deny'")
            }
            if ((Get-EffectiveAction -Permissions $json.permission -PermName "edit" -Target "frontend/src/.env.local") -ne "deny") {
                $failures.Add("$agent`: effective edit on 'frontend/src/.env.local' is not 'deny'")
            }
            if ($editChecks.ContainsKey($agent)) {
                foreach ($p in $editChecks[$agent].Allow) {
                    if ((Get-EffectiveAction -Permissions $json.permission -PermName "edit" -Target $p) -ne "allow") {
                        $failures.Add("$agent`: effective edit on '$p' is not 'allow'")
                    }
                }
                foreach ($p in $editChecks[$agent].Deny) {
                    if ((Get-EffectiveAction -Permissions $json.permission -PermName "edit" -Target $p) -ne "deny") {
                        $failures.Add("$agent`: effective edit on '$p' is not 'deny'")
                    }
                }
            }
        }
    }

    if ($failures.Count -gt 0) {
        Add-ReportRow -Item "Permission validation" -Status "FAIL" -Details ($failures -join "; ")
        throw ("Permission validation failed: " + ($failures -join "; "))
    }

    Add-ReportRow -Item "Permission validation" -Status "PASS" -Details "All 6 agents passed effective-precedence checks via 'opencode debug agent <name>'."
}

function Get-GitStatusMap {
    $lines = & git status --porcelain 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "git status --porcelain failed with exit code $LASTEXITCODE"
    }
    $map = @{}
    foreach ($rawLine in $lines) {
        $line = $rawLine.ToString().TrimEnd()
        if ($line.Length -lt 4) { continue }
        $status = $line.Substring(0, 2)
        $pathPart = $line.Substring(3).Trim('"').Replace("\", "/")
        if ($pathPart -match " -> (.+)$") {
            $pathPart = $Matches[1].Trim('"').Replace("\", "/")
        }
        $map[$pathPart] = $status
    }
    return $map
}

function Get-PreExistingHashes {
    param([hashtable]$GitMap)
    $hashes = @{}
    foreach ($p in $GitMap.Keys) {
        $full = Join-Path $Script:RepoRoot $p
        if (Test-Path $full -PathType Leaf) {
            $hashes[$p] = (Get-FileHash -Path $full -Algorithm SHA256).Hash
        }
    }
    return $hashes
}

# --- Main Execution ---
try {
    Write-Host "=== HackFusion OpenCode Multi-Agent Bootstrap ===" -ForegroundColor Cyan
    Assert-RepoRoot
    $ocVersion = Assert-OpenCodeVersion
    Write-Host "OpenCode CLI version: $ocVersion" -ForegroundColor Green

    $gitBeforeMap = Get-GitStatusMap
    $preHashes = Get-PreExistingHashes -GitMap $gitBeforeMap
    $discovered = Invoke-RepoDiscovery
    New-AgentFiles -Discovered $discovered
    Update-SecurityReviewer
    New-AgentsMd
    Test-AgentDebugPermissions

    $gitAfterMap = Get-GitStatusMap
    $allowedPrefixes = @($Script:ChangedFiles | Select-Object -Unique) + @(".opencode/backups/")
    $unexpected = New-Object System.Collections.Generic.List[string]
    $allGitPaths = @((@($gitBeforeMap.Keys) + @($gitAfterMap.Keys)) | Select-Object -Unique)

    foreach ($p in $allGitPaths) {
        $isAllowed = $false
        foreach ($ap in $allowedPrefixes) {
            if ($p -eq $ap -or $p.StartsWith($ap)) { $isAllowed = $true; break }
        }
        if ($isAllowed) { continue }

        $inBefore = $gitBeforeMap.ContainsKey($p)
        $inAfter = $gitAfterMap.ContainsKey($p)
        $statusChanged = (-not $inBefore) -or (-not $inAfter) -or ($gitBeforeMap[$p] -ne $gitAfterMap[$p])

        $hashChanged = $false
        if ($preHashes.ContainsKey($p)) {
            $full = Join-Path $Script:RepoRoot $p
            if (Test-Path $full -PathType Leaf) {
                $hashChanged = ((Get-FileHash -Path $full -Algorithm SHA256).Hash -ne $preHashes[$p])
            } else {
                $hashChanged = $true
            }
        }

        if ($statusChanged -or $hashChanged) {
            $tag = if (-not $inAfter) { "DISAPPEARED" } else { $gitAfterMap[$p] }
            $unexpected.Add("$p ($tag)")
        }
    }
    if ($unexpected.Count -gt 0) {
        Add-ReportRow -Item "Git safety" -Status "FAIL" -Details ("Unexpected modified/created paths: " + ($unexpected -join ", "))
        throw ("Unexpected Git modifications detected: " + ($unexpected -join ", "))
    }
    $preNote = if ($gitBeforeMap.Count -gt 0) { "Pre-existing: " + ($gitBeforeMap.Keys -join ", ") } else { "Pre-existing: none" }
    $newNote = "Setup-written: " + (($Script:ChangedFiles | Select-Object -Unique) -join ", ")
    Add-ReportRow -Item "Git safety" -Status "PASS" -Details "$preNote | $newNote"

    Write-Host "`n=== Setup Report ===" -ForegroundColor Cyan
    $Script:Results | Format-Table -AutoSize -Wrap

    if ($Script:BackupRoot) {
        Write-Host "Backups saved to: $($Script:BackupRoot)" -ForegroundColor Yellow
        Write-Host "Recovery: Copy-Item -Path '$($Script:BackupRoot)\*' -Destination '$($Script:RepoRoot)' -Recurse -Force" -ForegroundColor Yellow
    }

    Write-Host "Bootstrap completed successfully." -ForegroundColor Green
    exit 0
}
catch {
    Write-Error "Bootstrap failed: $($_.Exception.Message)"
    if ($Script:ChangedFiles.Count -gt 0) {
        Write-Host "Modified/created files before failure: $($Script:ChangedFiles -join ', ')" -ForegroundColor Yellow
    }
    if ($Script:BackupRoot) {
        Write-Host "Backups preserved at: $($Script:BackupRoot)" -ForegroundColor Yellow
        Write-Host "Recovery: Copy-Item -Path '$($Script:BackupRoot)\*' -Destination '$($Script:RepoRoot)' -Recurse -Force" -ForegroundColor Yellow
    }
    exit 1
}
