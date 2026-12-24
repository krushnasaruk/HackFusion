# TakrarSetu: Product Requirements

Source: the HackFusion 4.0 brief at https://hackfusion.in/problem-statement and the three official CSV files in `datasets/official/`.

## 1. Problem

A district grievance portal today is "submit and wait". The citizen fills in a form, does not know which department has it, and often finds it marked closed while the problem remains. Officers sort complaints by hand, see the same broken pipe reported many times, and learn about missed deadlines after they are missed.

## 2. Product

TakrarSetu is an agentic system for Nanded district (16 talukas, 20 departments, 30 complaint types). It talks with the citizen in Marathi, Hindi or English, prepares a structured complaint, finds the responsible department, warns officers before a deadline is missed, and closes a case only after the citizen agrees.

Core rule: **AI recommends, a fixed policy decides, an authorised service acts.**

## 3. Users

| User | Needs |
|---|---|
| Citizen | Report in their own language, by text or voice, on a phone. Know who has the complaint and by when. Say "not fixed" and have it reopened. |
| Department officer | See only their department's cases, with a summary, similar past cases, duplicates and deadline risk. |
| Supervisor | See overdue and at-risk cases, reassign, approve sensitive cases. |
| Administrator | Load categories and departments, check policy, inspect every AI decision. |

## 4. Goals

1. A citizen can file a complaint without knowing the department.
2. Sensitive cases always reach a person and are never closed automatically.
3. Every AI decision can be explained later from the audit log.
4. New, unseen complaints work, because categories come from the category master and not from code. Judging uses fresh cases.

## 5. Not in scope

- Automatic rejection of a complaint, or any decision about legal liability.
- Real contact with government offices. All contacts and webhooks in the data are placeholders.
- Payments, identity-card verification, and data from outside Nanded.

## 6. Requirements

Status: **Built** works in the code today. **Partial** has a stated gap. **Planned** is not in the code.

| ID | Requirement | Status |
|---|---|---|
| R1 | Text intake in Marathi, Hindi and English with a draft the citizen confirms | Built on web form and chat channel |
| R2 | Web chat instead of a form | Planned |
| R3 | Voice intake | Planned |
| R4 | Categories, departments, SLA days and policy flags from the official sheets | Built |
| R5 | Sensitive and identity-hiding cases go to human review and are never closed automatically | Built |
| R6 | Low-confidence AI results go to human review | Built, threshold 0.75 |
| R7 | Top matching past cases shown to officers | Built on 800 official cases; mock embeddings by default |
| R8 | Duplicate grouping where each complaint keeps its own ID | Built |
| R9 | SLA breach and recurrence alerts | Partial: the model is trained on older synthetic data, not the official history |
| R10 | Routine cases resolved by AI | Planned: AI proposes, citizen confirms |
| R11 | Work order or webhook on route, resolve and escalate | Planned: endpoints are stored but nothing calls them |
| R12 | Status updates to the citizen | Partial: in-app works; WhatsApp and email need credentials |
| R13 | Citizen confirms or disputes; a dispute reopens the case | Built |
| R14 | Officer view with AI summary, confidence, policy reason, duplicates and SLA alerts | Built |
| R15 | Citizen sentiment in the officer view | Planned |
| R16 | Priority from severity, urgency and affected population | Partial: no severity or population input |
| R17 | Audit log of each AI decision: model, confidence, time, reason | Built |
| R18 | Public live trace link | Planned: Langfuse code exists, keys and a public project are missing |
| R19 | First-time citizens can file on the web without an existing complaint ID | Planned, needs a decision (section 9) |
| R20 | Hotspot map, before/after photo check | Optional bonus |

## 7. Main journeys

**Routine.** A citizen writes "pipeline leaking near Shivaji Nagar, Nanded". The system suggests Water Supply: Pipeline leakage, shows the draft, and the citizen confirms. Policy selects the Water Supply Department with a 3-day limit, and the case appears in its queue. The officer proposes a resolution. The citizen confirms and the case is resolved.

**Sensitive.** A citizen reports harassment. The category is marked sensitive and identity-hiding. The case goes to the District Women Support Cell with a 1-day limit, the identity is masked, and a person must handle it.

**Duplicate and escalation.** Several people report the same blocked drain. Each keeps an ID, the cases are linked to one incident, and the supervisor sees the rising SLA risk and escalates.

## 8. Success measures

| Measure | Target |
|---|---|
| Correct category on unseen complaints | At least 85%, measured with a real model on a held-out set |
| Sensitive complaints sent to human review | 100% |
| Cases closed without citizen confirmation | 0 |
| AI decisions with an audit record | 100% |
| Time to file a complaint | Under 2 minutes |

The first target is not measured yet. The built-in mock AI matches all 800 official history rows, but its keywords were written with those rows in view, so that figure does not predict results on new complaints.

## 9. Open decisions

1. How does a first-time citizen prove who they are on the web: phone OTP, or anonymous filing with a tracking code?
2. Which WhatsApp number will be used? It replaces Telegram.
3. Which AI provider and key will be used in the demo?

## 10. Submission checklist

- Repository with a README that explains the mock APIs.
- Public trace link.
- Demo video of 2 to 5 minutes: one routine case resolved, one sensitive case in human review, one duplicate or escalation.
