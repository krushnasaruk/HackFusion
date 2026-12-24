# Documentation Checklist

Check these before a release or submission.

## Content

- [x] PRD, TRD, UI-UX, DB schema, security and design documents exist.
- [x] Each requirement is marked built, partial or planned.
- [x] College and hostel wording is removed from product documents.
- [x] README explains the mock APIs and data.
- [ ] README links to the public trace and the demo video.
- [ ] Open decisions in the PRD are answered.
- [ ] Hindi and Marathi category names are reviewed by a fluent speaker.

## After a code change

| Change | Update |
|---|---|
| Feature finished | `PRD.md` status, `progress.md` |
| New table or column | `DB-SCHEMA.md` |
| New endpoint or setting | `TRD.md`, `DEPLOYMENT.md` |
| New component or integration | `ARCHITECTURE.md` |
| Access, privacy or AI rule | `SECURITY.md` |
| Lasting decision | `MEMORY.md` |

## Word limits

Run from the project root:

```bash
wc -w CLAUDE.md MEMORY.md progress.md docs/*.md
```

| File | Limit |
|---|---:|
| `CLAUDE.md` | 800 |
| `MEMORY.md` | 400 |
| `progress.md` | 500 |
| `PRD.md`, `TRD.md` | 1,500 |
| `ARCHITECTURE.md`, `UI-UX.md`, `DESIGN.md` | 1,200 |
| `DB-SCHEMA.md`, `SECURITY.md` | 1,000 |
| `docs/README.md`, this file | 300 |
