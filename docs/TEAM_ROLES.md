# ProofTest AI Team Roles (Proposed Assignments)

> **Status:** Placeholder assignment proposal aligned with `AGENTS.md`. Replace Member 1–6 with actual names after the team confirms assignments. Product scope and expected behavior require approval from all six members.

Ownership identifies the primary point of contact and a backup. It does not grant unilateral authority over shared contracts. Notify affected owners before changing API, database, agent, or execution boundaries. Cross-area changes receive review from affected owners.

| Member | Primary responsibility | Backup responsibility | Primary modules / artifacts |
| --- | --- | --- | --- |
| Member 1 | Frontend | Backend/API integration | `frontend/`; React/TypeScript UI, typed API client, user flows, loading/error states |
| Member 2 | Backend and database | AI agent/backend integration | FastAPI application, API contracts, PostgreSQL schema and migrations, persistence |
| Member 3 | Code intelligence and AST | QA analysis fixtures and regression checks | AST/Ruff analysis, finding model/source locations, safe parsing fixtures |
| Member 4 | AI agents and orchestration | Backend/agent integration | LangGraph workflows, Gemini adapter, tool policy, advisory output validation |
| Member 5 | QA and verification | Code intelligence test coverage | Pytest strategy, API/integration verification, regression and release evidence |
| Member 6 | DevOps, security, and deployment | Backend runtime and deployment integration | GitHub Actions, Docker isolation, secrets, AWS design, operational docs |

## Responsibilities and collaboration

- **Frontend:** Keep UI components small and accessible; coordinate request/response changes with Backend and database. Never place provider credentials in the client.
- **Backend and database:** Own thin FastAPI routes, application boundaries, validation, data access, and migrations. Coordinate contracts with every consumer.
- **Code intelligence and AST:** Keep static analysis non-executing; provide normalized findings and clear parse errors. Work with QA on malicious and malformed inputs.
- **AI agents and orchestration:** Keep LangGraph bounded and observable; use Gemini only server-side; treat source and generated output as untrusted and advisory. Coordinate allowed tools with Security and Backend.
- **QA and verification:** Keep tests deterministic; verify expected and failure behavior, authorization, data boundaries, and execution configuration. Do not run untrusted code on the host.
- **DevOps, security, and deployment:** Define safe CI, secret handling, container/image controls, and a cost-conscious AWS plan. Do not provision or deploy until architecture, cost, and rollback plans are reviewed.

Backups help review or maintain an area when its primary owner is unavailable; the primary owner remains involved in shared-interface decisions. The six members collectively approve product scope and expected behavior before proposals become requirements. At least one non-author reviewer is required for every pull request, plus affected owners for cross-boundary work.

## Proposed collaboration flow

Agree on task and acceptance criteria; identify owner, backup, dependencies, and security/data impact; discuss shared contracts early; implement a small vertical slice; add tests and docs; open a focused pull request; obtain independent and affected-owner review; merge only after CI passes. During architecture phase, assignments remain placeholders and do not authorize implementation.

## Decisions requiring approval

Member names and assignment confirmation; whether backups are paired as listed; decision authority for cross-team disputes; owner of release approval and incidents; expected time commitment; and the final scope/acceptance criteria approved by all six members.
