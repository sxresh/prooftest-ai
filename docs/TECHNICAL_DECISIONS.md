# Technical Decisions and Open Prerequisites

**Updated:** 2026-11-15

This log records choices already approved in `MVP_DECISIONS.md` and unresolved implementation prerequisites from `IMPLEMENTATION_ROADMAP.md`. It does not grant new approval or change the API, product scope, security boundary, or infrastructure plan.

## Approved baseline

- One React/TypeScript frontend and one FastAPI modular monolith backed by PostgreSQL.
- Synchronous single-file Python analysis using AST and controlled Ruff; submitted code is never executed.
- Google OIDC Authorization Code with PKCE and server-side HTTP-only sessions; session-bound CSRF and exact Origin checks protect state changes.
- Owner-scoped analysis history, 30-day completed-result retention, and 24-hour safe failed-attempt metadata.
- Static analysis works without AI. Gemini is opt-in, disabled by default, and requires explicit privacy disclosure before source transmission.
- GitHub access is read-only if approved and enabled; no write-back.
- Docker execution is excluded from the MVP. AWS provisioning/deployment requires an approved plan.

## Unresolved prerequisites

| Decision | Current state | Required before dependent work |
|---|---|---|
| GitHub authorization mechanism and exact scopes | Unresolved | Select a per-user, selected-repository, read-only flow and revocation behavior before enabling GitHub input. Public-repository behavior also needs an explicit decision. |
| Gemini model and current rate card | Unresolved | Choose a model and verify current pricing before enabling paid calls or implementing spend reservation assumptions. |
| Gemini secret delivery and rotation ownership | Unresolved | Select the approved server-side secret mechanism and operating owner. Do not place credentials in source or frontend configuration. |
| AWS service shortlist, budget, access, rollback, teardown | Unresolved | Review and approve a costed plan before provisioning or deploying. |
| Cleanup cadence, backup deletion timing, monitoring, incident response | Unresolved | Assign operational owners and document verified procedures before production readiness claims. |
| CI workflow and branch protection evidence | Not found in the current repository audit | Select exact checks and enforce PR/review protections; do not claim CI or branch protection is active without evidence. |

The frontend currently uses Node's built-in test runner, as recorded by `frontend/package.json`; the test command is `npm test`. No dependency change is required for that choice at this checkpoint.
