# Project Memory

**Product:** TakrarSetu, a citizen grievance system for Nanded district, for the HackFusion 4.0 brief. It started as a college and hostel system; that direction is dropped.

## Decisions

- District version, not college. Official files in `datasets/official/` are the source of categories, departments and policy.
- One category code per sheet row (`c001` to `c030`), because policy flags differ inside a category.
- AI may propose a fix for routine cases. The citizen always confirms before closure.
- The product name is TakrarSetu (since 2026-12-23). Technical identifiers keep `hackfusion`: logger, token issuer, database and its user, Docker user. Complaint IDs keep the `HF-` prefix.
- WhatsApp replaces Telegram.
- All pages share the landing page design. Rules are in [docs/UI-UX.md](docs/UI-UX.md).
- Migrations `0001` to `0009` are never edited.

## Constraints

- Judging uses unseen complaints. Do not hard-code categories or tune to the supplied history.
- The backend cannot run on Cloudflare Workers.
- Emails and webhook IDs in the official files are placeholders. Never contact them.

## Traps

- Mock AI matches keywords. Good demo results do not mean good results on new complaints.
- `student` is the stored role value for a citizen. Show "Citizen" in the interface.
- `ai_execution_traces.status` accepts five values only. Other values lose the whole trace, with just a warning in the log.
- Live-update events must stay unnamed, or the browser ignores them.
- `datasets/mock_grievance_history.csv` (old, for tests) and `datasets/official/mock_grievance_history.csv` are different files.
- `setup-hackfusion.ps1` overwrites `AGENTS.md`.

## Where to look

- Status and next steps: [progress.md](progress.md)
- Documents: [docs/README.md](docs/README.md)
- Rules: [AGENTS.md](AGENTS.md)
