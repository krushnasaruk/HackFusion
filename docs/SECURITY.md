# Security, Privacy and Responsible AI

Release checks are in [SECURITY_CHECKLIST.md](../SECURITY_CHECKLIST.md). Incident steps are in [INCIDENT_RESPONSE_GUIDE.md](../INCIDENT_RESPONSE_GUIDE.md).

## 1. What we protect

| Asset | Main risk |
|---|---|
| Identity of a citizen in a sensitive case | Exposure to staff, logs or an AI provider |
| Complaint text and location | Reading by another department or citizen |
| Status and closure | False closure, AI acting without permission |
| Audit records | Change or deletion |
| Keys and tokens | Leak through code, logs or the browser |

## 2. Access

| Role | Can see | Can do |
|---|---|---|
| Citizen (`student` in code) | Own complaints only | File, answer, confirm, dispute |
| Officer | Own department | Investigate, ask, propose a fix, escalate |
| Supervisor | Own department, or all when no department is set | Assign, approve, sign off sensitive cases |
| Admin | All | Load data, view policy and AI traces |

- Tokens are signed (HS256), expire, and carry role and department.
- A citizen token from the one-time code works for one complaint only.
- One-time codes are stored as a keyed hash, expire, and lock after too many tries.
- Live updates use a ticket that works once, not the token in the URL.
- Demo accounts exist for development only. The API refuses to start in production when they are on.
- Developer sign-in needs no password. It is off by default and refused in staging and production, and the production site does not show its buttons.

## 3. Sensitive cases

Five official categories are marked sensitive and identity-hiding: exposed wire (C010), women safety (C017), child protection (C018), public threat (C026), confidential medical access (C030).

For these cases:

1. A person must review. Automatic resolution and closure are blocked in the policy engine and by database rules.
2. Identity is masked in staff views, summaries, logs and notifications.
3. A supervisor or admin signs off, after the citizen confirms.
4. Past sensitive cases appear in search without their text.
5. The marking cannot be removed by a later decision.

Masking hides identity from normal views. Audit access still allows an authorised person to trace a case, so we do not promise full anonymity.

## 4. Responsible AI

| Rule | How it is enforced |
|---|---|
| AI never rejects a complaint | Blocked in policy and by a database rule |
| AI never closes a complaint | Closure needs the citizen's confirmation |
| AI output is a suggestion | Officer actions are separate from AI suggestions |
| Low confidence goes to a person | Threshold 0.75 |
| AI cannot invent a category | Only active codes are accepted |
| Every AI decision can be checked | `audit_logs` with model, confidence, time and reason |
| No decision on liability | Not a feature, and prompts must not ask for one |

Citizen text and past cases are treated as data, not instructions. Model output with script, HTML, SQL or links is rejected.

## 5. Privacy

- Collect only what the department needs to act.
- Raw complaint text, names and contacts do not go into audit rows, traces or prediction features.
- With a real AI provider, complaint text leaves our servers. Before enabling it: choose a provider that does not train on the data, state this in the privacy notice, and remove names and phone numbers first. This removal is **not built yet**.
- Voice audio (planned) is deleted after transcription.
- Retention periods are **not defined or enforced yet**.
- Use synthetic data only in tests and demos.

## 6. Application controls

- Strict input checks. Unknown fields are refused.
- CSV import refuses spreadsheet formulas and oversized files.
- SQL uses bound parameters.
- Security headers, a content policy and an exact CORS list.
- Rate limits, with proxy headers trusted only from listed addresses.
- Incoming webhooks are verified: a secret header for Telegram, an HMAC signature for WhatsApp. Repeats are ignored.
- Model files are checked with SHA-256 before loading.

## 7. Secrets

- Only in `backend/.env` or the host's secret store. `.env.example` has names only.
- Never in Git, logs, tickets or the frontend. Values that start with `NEXT_PUBLIC_` are public.
- Change a key at once if it was shared.

## 8. Audit

`audit_logs` and `policy_decisions` have triggers that refuse update, delete and truncate. In production the application's database user must also lose those rights (SQL in the checklist).

## 9. Known gaps

| Gap | Action |
|---|---|
| Complaint text is not encrypted by the application | Use disk encryption; consider field encryption for sensitive cases |
| Personal data is not removed before AI calls | Build before a real provider is enabled |
| No retention or deletion job | Define periods, add a job |
| The access token is in the browser's session storage | Move to a secure, HTTP-only cookie |
| `/docs` is open on every environment | Turn it off in production |
| First-time web citizens have no sign-in | Decide on phone OTP or a tracking code |
| No outside security test | Do one before public use |

## 10. Rules for contributors

1. Never weaken policy, masking or a failing security test to make something work.
2. New endpoints need a role check and a department check, each with a test.
3. New outgoing data (AI, webhooks, traces) needs a review of what it contains.
4. Do not contact the email addresses or webhook IDs in the official files. They are placeholders.
