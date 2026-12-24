# Software Design

How the main parts behave and why. Components are listed in [ARCHITECTURE.md](ARCHITECTURE.md), tables in [DB-SCHEMA.md](DB-SCHEMA.md).

## 1. Principles

1. **AI recommends, policy decides, a service acts.** No AI code writes a complaint status, department or closure.
2. **One workflow for all channels.** Web, Telegram and WhatsApp call the same services.
3. **Fail to a person.** When something is unknown, missing or broken, the case goes to human review.
4. **Policy comes from data.** Categories, departments, SLA days and flags are rows, not code.
5. **Nothing is lost.** Duplicates are linked, not merged. Audit rows cannot be edited.

## 2. AI triage

LangGraph workflow in `app/ai/orchestration/`:

```text
detect_language
  -> extract_grievance            fails -> manual intake
  -> classify_category
  -> validate_and_check_missing
       -> clarification           asks one question, then stops
       -> evaluate_policy         fails -> human review
            -> human_review_check
```

- `classify_category` gets the active categories from the database and must pick one of them.
- After policy, staff callers also get similar past cases. Citizens do not.
- Each run writes one `AI_SYSTEM` audit row and one trace row per step.
- Trace steps are stored as `completed` or `failed`. The detailed step result is kept in the row's summary.

### The "agents"

| Role | Code | May do | May not do |
|---|---|---|---|
| Intake and triage | `AITriageService` | Suggest a draft, ask a question | Save a complaint |
| Policy gate | `DeterministicPolicyEngine` | Decide review, department and SLA | Use AI |
| Case memory | `HistoricalRetrievalService` | Show similar past cases | Treat them as a decision |
| Duplicate finder | `DuplicateDetectionService` | Score and explain | Merge or close |
| Prediction | `SLAPredictionService`, `PrioritizationService` | Warn, recommend | Escalate without approval |
| Case worker | `ComplaintWorkflowService` | Act for a signed-in person | Skip citizen confirmation |

## 3. Policy decision

Checked in this order. Each result stores its reasons.

1. Automatic rejection is always blocked.
2. Unknown or inactive category: human review, no department guessed.
3. Sensitive category: human review, identity masked, no automatic closure.
4. Confidence missing or below 0.75: human review.
5. Department from the active mapping. No match: unassigned queue.
6. Automatic resolution is allowed only if the category allows it and every check above passed.

A complaint that was once marked sensitive cannot be made less sensitive by a later decision.

## 4. Complaint states

```text
awaiting_review -> under_review -> resolution_proposed -> resolved -> closed
                     |    ^               |                  |
                     v    |               +---- dispute -----+--> reopened -> under_review
              clarification_requested
```

- Only the citizen who owns the complaint can confirm or dispute.
- A sensitive case goes back to `under_review` after the citizen confirms, and a supervisor signs it off.
- A dispute increases `dispute_count` and records the reason.

## 5. Duplicates

Score = 0.45 meaning + 0.30 place + 0.15 time + 0.10 category, within 168 hours.

| Score | Result |
|---|---|
| 0.80 and above | Likely duplicate |
| 0.60 to 0.79 | Related incident |
| Below | Similar but separate, or not enough evidence |

An officer confirms the link. Each complaint keeps its ID, history and citizen.

## 6. Case memory

- The 800 official cases are stored with a 384-number vector and searched by cosine similarity.
- Top 5, minimum similarity 0.35.
- Text from past cases is cleaned before use, and sensitive cases are shown without details.
- The result says what matched, what differs and that past outcomes are not a promise.

## 7. Official data adapter

The importers already validate rows, check references and write audit records. The adapter (`app/master_data/official_dataset.py`) only changes the column format, so there is one import path for both the script and the admin page.

Category labels in Hindi and Marathi are in `app/models/category_labels.py`. The key is the English name. A fluent speaker should review them before launch.

`TEMPORARY_CATEGORY_CATALOGUE` holds five older categories. They are used only when the database has no master data, and the tests depend on them.

## 8. Live updates

1. The browser exchanges its token for a ticket that works once and lasts 60 seconds.
2. It opens `/events/stream` with the ticket.
3. The server sends only events for that person's role, department or complaint.
4. When the connection drops, the browser asks for a new ticket after 5 seconds.

Events live in the memory of one API process. More than one API process needs a shared broker.

## 9. Planned designs

**AI-proposed resolution.** When a decision allows it, the system writes a proposed resolution with the past cases it used and moves the case to `resolution_proposed` as `AI_SYSTEM`. The citizen confirms or disputes as usual. Nothing closes without the citizen.

**Webhooks.** On assign, resolve and escalate, write an outbox row in the same transaction. The worker sends it to the mock endpoint, retries, and stores each result. The complaint is saved even if the endpoint is down.

**Priority.** Combine severity (from the category's default priority), urgency (from the text) and affected population (people named in the text and linked complaints). Show the parts, not only the total. The number of submissions alone must not raise priority.

**Voice.** Record in the browser, transcribe, show the text, let the citizen correct it, then continue as text. Delete the audio after transcription.
