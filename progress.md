# Progress

Updated: 2026-12-24

## Objective

Turn the college prototype into TakrarSetu, the Nanded district grievance system and close the gaps against the official brief.

## Done

- Renamed to TakrarSetu.
- Official files load into the database: 20 departments, 30 categories, 800 past cases with vectors.
- Hindi and Marathi names for all 30 categories.
- Citizen form uses the live categories. Chat messages, AI questions and the mock AI use district wording, places and talukas.
- Demo accounts for the water department.
- Landing page rewritten for the district, with a new opening film and 13 new photos.
- All other pages redesigned to match it, on phone and desktop.
- Developer sign-in without a password, for development only.
- Old report files removed. Specifications written and guides updated.

Faults found and fixed on the way:

- Web complaints and AI drafts were refused because the JSON header was missing.
- The AI step records were never saved on PostgreSQL because of an invalid status value.
- Live updates in the browser used a wrong address and event format.
- The Admin page crashed on real data.
- "Too many requests" replies looked like a connection fault in the browser.
- After a citizen confirmed a protected case, the pages did not show that a supervisor must close it.

## Verified on 2026-12-24

- Backend: 226 tests pass (unit and PostgreSQL integration), `ruff` and `mypy` clean.
- Frontend: lint, types, 9 tests and the production build pass.
- In the browser, one full case: report, question, answer, fix, rejection, second fix, confirmation, supervisor closure.
- All pages opened at 1440 and 390 pixels wide without errors or sideways scrolling.

## Not verified

- Real AI and embedding models. Everything above uses the mock providers.
- Telegram, WhatsApp and Langfuse with live accounts. Docker images.
- Hindi and Marathi wording by a fluent speaker.

## Blocked on a decision or key

1. AI provider key.
2. Langfuse keys and a public project.
3. WhatsApp number and Meta credentials.
4. How first-time citizens sign in on the web.

## Next

1. AI-proposed resolution for routine cases, confirmed by the citizen.
2. Web chat and voice intake.
3. Mock webhook and work-order sender; sentiment, severity and affected population.
4. Train the SLA model on the official history.
5. Public trace link. Department and time limit on the citizen pages (the citizen API does not return them).

Small fix waiting: `docker-compose.yml` passes `AI_API_KEY` and `AI_BASE_URL` only to the worker.
