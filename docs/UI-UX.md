# UI and UX Specification

All screens share one design since 2026-12-24. This file fixes what the screens must do, and the brand values in code.

## 1. Design goals

1. A citizen with little digital experience can file a complaint on a cheap phone.
2. The citizen always knows three things: who has the case, by when, and what they can do next.
3. An officer sees what needs action first.
4. AI output is labelled as a suggestion, never as a fact.

## 2. Screens

| Route | User | Purpose | State |
|---|---|---|---|
| `/` | Everyone | Landing page | Built for Nanded district. States that this is a prototype on synthetic data |
| `/login` | Everyone | Staff login, citizen code check. Developer buttons in development only | Built |
| `/track/new` | Citizen | File a complaint | Built as a form. Chat and voice planned |
| `/track` | Citizen | List of own complaints | Built |
| `/track/[complaintId]` | Citizen | Progress, clarification, confirm or dispute | Built |
| `/track/preferences` | Citizen | Notification choices | Built |
| `/dashboard` | Officer | Summary and work queue | Built |
| `/dashboard/complaints` | Officer | Search and filter | Built |
| `/dashboard/complaints/[complaintId]` | Officer | One case with AI help and actions | Built, sentiment missing |
| `/dashboard/incidents` | Officer, supervisor | Duplicate groups | Built |
| `/dashboard/supervisor` | Supervisor | SLA risk, workload, approvals | Built |
| `/dashboard/admin` | Admin | Load data, view policy | Built |
| `/dashboard/observatory` | Admin | AI runs, step by step | Built |

## 3. Citizen intake

### Today (form)

1. Choose language, category, urgency, location and description.
2. "Suggest the type for me" asks the AI for a category and location. The citizen can change both.
3. A review step, then submit.
4. A receipt with the complaint ID.

Category names appear in the chosen language. A confidential category shows a notice that an authorised officer reviews it, that identity is hidden in the review, and that it is never closed automatically.

### Target (chat and voice)

1. One text box and one microphone button. No category question first.
2. The assistant answers in the citizen's language and asks at most one question at a time, only for missing facts.
3. It shows a draft card: problem, category, place, department, time limit.
4. Buttons: "Correct, send" and "Change something".
5. The receipt shows the ID, department and time limit.

Rules:

- Voice text is shown and can be edited before it is used.
- The citizen can always switch to the form.
- For a sensitive case, show the confidential notice before asking for any detail. Do not ask for details that the officer does not need.
- If there is immediate danger, show the emergency number 112 first.

## 4. Citizen tracking

- Progress in plain words: Received, With department, Your answer needed, Fix proposed, Resolved, Reopened.
- After the citizen says yes to a protected case: "Fix confirmed". A supervisor closes it.
- "Fix proposed" shows what was done, with two equal buttons: "Yes, it is fixed" and "No, it is not fixed". The second asks for a reason.
- An AI-proposed fix is labelled "Suggested by AI. Nothing closes until you confirm."

## 5. Officer case view

Order on the page:

1. Case ID, status, time left, department.
2. The citizen's own words, then the AI summary labelled as AI.
3. Policy result: needs human review or not, and the reasons.
4. AI confidence as a number and a word (high, medium, low).
5. Sentiment (planned).
6. Similar past cases with outcome and similarity.
7. Possible duplicates with the reason and a "Link" button.
8. SLA risk with its main causes.
9. Actions: ask the citizen, add a note, propose a fix, escalate.

Masked identities show "Hidden for this category", not an empty field.

## 6. States every screen needs

| State | Rule |
|---|---|
| Loading | Placeholder in the shape of the content |
| Empty | Say why it is empty and what to do next |
| Error | Say what failed and offer a retry. Keep what the user typed |
| No permission | Say which role is needed |
| Live updates off | Show "Reconnecting" at the bottom after 4 seconds. The page still works |

## 7. Language and text

- English, Hindi and Marathi on every citizen screen. Today only category names, chat replies and AI questions are translated. Form labels are still English.
- Short sentences and common words. No internal codes on citizen screens.
- Marathi and Hindi text can be about a third longer. Buttons must not cut it.
- Say "WhatsApp", not "Telegram", in new screens.
- Say "citizen", never "student". The word `student` still exists in code as a stored role value.
- Do not claim that the system is an official government service.

## 8. Accessibility (WCAG 2.2 AA)

- Text contrast 4.5:1 or better.
- Touch targets at least 44 by 44 pixels.
- Every field has a linked label.
- Status uses text and an icon, not colour alone.
- Full keyboard use with a visible focus ring.
- Page language is set for screen readers when the citizen changes language.
- Motion stops when the device asks for reduced motion.

## 9. Brand values in code

Defined in `frontend/src/app/globals.css`.

| Token | Value | Use |
|---|---|---|
| `--color-brand` | `#2b5597` | Main buttons and links |
| `--color-brand-ink` | `#1c3049` | Headings |
| `--color-brand-deep` | `#244873` | Hover, dark areas |
| `--color-brand-pale` | `#bee9f8` | Highlights |
| `--color-brand-tint` | `#f6fbfe` | Section background |
| `--color-iron` | `#4d5155` | Body text |

Shared parts are in `frontend/src/components/`: `AppShell` (header, tabs, alerts), `ui` (notices, fields, figures, loading), `Progress`, `StatusBadge`.

Rules for every screen: white base, one blue for actions, 4px corners, no shadows, lines instead of boxes.

Dashboard figures: at most seven on a page. Each has a name, the number, what it counts, and where possible a link to the cases behind it. Say when a figure comes from synthetic data.

## 10. Images

- Real district scenes: roads, water points, bus stands, government offices.
- Use each image once in the whole site.
- No readable faces of real people without permission.
- The hero is a video with text over it, a still image as fallback, and no sound.
- Photos under Creative Commons need a credit. The list is in the landing page footer; update it when a photo changes.
