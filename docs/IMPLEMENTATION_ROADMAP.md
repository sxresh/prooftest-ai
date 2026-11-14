# ProofTest AI — 24-Week MVP Implementation Roadmap

> **Basis:** This plan follows `AGENTS.md`, the six current design documents, and the all-six-approved `MVP_DECISIONS.md`. It plans implementation work; it does not change scope or architecture decisions. The numeric ceilings in `MVP_DECISIONS.md` remain provisional until validated. No MVP task runs submitted code, generated tests, builds, or package scripts in Docker or on the host.

## Planning assumptions and governance

- The schedule is 24 consecutive development weeks for six student developers contributing part-time. It prioritizes one vertical slice: authenticated single-file Python analysis, durable result history, optional Gemini advice, read-only GitHub file input, and an MVP demonstration. If the team has materially less than roughly 6–8 focused hours per person per week, preserve the order and extend the calendar rather than skipping security or review gates.
- Architecture is a single React/TypeScript frontend, a FastAPI/Python modular monolith, and PostgreSQL. Use only the approved stack. Google OIDC is approved; Week 1 resolves remaining technical and operational choices (GitHub authorization, frontend test tooling, Gemini model, AWS services) with affected owners. Do not adopt a new technology until the team approves it.
- Approved MVP behavior governs this plan: synchronous analysis; one `.py` file per request; AST/Ruff findings are deterministic; Gemini is opt-in and advisory; results are persisted without raw source for 30 days; authentication/ownership checks are mandatory; GitHub access is read-only; Docker execution is excluded.
- Every code or documentation change uses a short-lived branch from `main` and a focused pull request. Every PR needs at least one reviewer who did not author it; cross-boundary changes also need the affected primary owner(s). Required CI checks must pass before merge. No direct commits or force-pushes to `main`.
- **Interface gate:** Before parallel implementation, the responsible owners agree on the request/response types, finding/suggestion provenance, persistence fields, and error behavior in a contract PR. Consumers branch from the merged contract. A proposed change to a shared contract is discussed with affected owners first, updated in the contract, reviewed, and merged before dependent code. Do not maintain private competing interface drafts.
- Integrate at the end of every week. The larger checkpoints are Weeks 4, 8, 12, 16, 20, and 24. Each checkpoint produces one integrated build, test results, unresolved-blocker list, and next-week contract.

## Team ownership

These assignments preserve the placeholders in `AGENTS.md` and `TEAM_ROLES.md`; they do not invent names. A backup helps review and maintain the primary area and participates in shared-interface work.

| Member | Primary ownership | Backup ownership |
| --- | --- | --- |
| Member 1 | Frontend: React/TypeScript screens, typed API client, accessible states | Backend/API integration |
| Member 2 | Backend and database: FastAPI contracts, persistence, migrations, ownership checks | AI agent/backend integration |
| Member 3 | Code intelligence: Python AST, Ruff adapter, deterministic findings | QA analysis fixtures and regression checks |
| Member 4 | AI agents: Gemini adapter and bounded LangGraph workflow | Backend/agent integration |
| Member 5 | QA and verification: Pytest strategy, integration/security regression evidence | Code intelligence test coverage |
| Member 6 | DevOps, security, and deployment: GitHub Actions, secrets, operational controls, AWS plan | Backend runtime and deployment integration |

## Phase 1 — Decisions, contracts, and delivery foundation (Weeks 1–4)

### Week 1 — Implementation kickoff and technical prerequisites

- **Primary:** Member 2. **Backup:** Member 6. All six attend the scope and risk review.
- **Tasks:** Translate approved MVP decisions into a dependency checklist without changing them. Assign owners and due dates for remaining technical/operational choices: Google OIDC environment configuration and provider integration, GitHub read-only authorization mechanism, React-compatible test tooling, Gemini model and current rate card, and AWS service shortlist/cost/rollback plan. Confirm that GitHub input is included in this 24-week target, but may not block the text-source vertical slice.
- **Dependencies:** All-six-approved `MVP_DECISIONS.md`.
- **Deliverables:** Technical decision log, named task owners/backups, risk register, and fixed MVP exclusions.
- **Acceptance:** Every unresolved choice has an owner and target week; all six confirm no proposed change to the approved scope, 30-day retention, synchronous processing, opt-in AI, provisional limits, or no-execution rule.

### Week 2 — Freeze API and data contracts

- **Primary:** Member 2. **Backup:** Member 1.
- **Tasks:** Turn the proposed API into an implementation contract: synchronous `POST /api/v1/analyses` returning `201`, owner-filtered list/retrieve/delete behavior, request and response schemas, error envelope, finding provenance, suggestion fields, and AI failure fallback. Reconcile the API with approved 30-day PostgreSQL history; add the approved history-list behavior to the contract before coding. Decide the status/error representation and pagination needed for that bounded history.
- **Dependencies:** Approved identity design and Week 1 implementation/configuration planning; API, database, and MVP decision docs.
- **Deliverables:** Reviewed API/data-contract PR and a shared typed-schema agreement for frontend and backend work.
- **Acceptance:** Frontend, backend, analysis, and QA owners approve one request/response example for text input, GitHub input, static findings, AI suggestions, and each expected error; no conflicting interface draft remains.

### Week 3 — Repository conventions and local development baseline

- **Primary:** Member 6. **Backup:** Member 2.
- **Tasks:** Agree on the existing `backend/`, `frontend/`, `tests/`, `docs/`, and `scripts/` conventions. Select approved dependency versions, backend Ruff/Pytest commands, frontend type-check/lint/test commands, migration mechanism, and non-secret configuration variable names. Establish branch/PR template guidance in documentation only where useful; avoid placeholder packages and speculative infrastructure.
- **Dependencies:** Week 1 tooling and integration selections; Week 2 contracts.
- **Deliverables:** Reviewed setup/configuration documentation and reproducible local-check command list.
- **Acceptance:** Each member can follow the documented setup plan; each selected tool/version has an owner and rationale; no secret value or unapproved service is introduced.

### Week 4 — CI and `main` protection checkpoint

- **Primary:** Member 6. **Backup:** Member 5.
- **Tasks:** Establish GitHub Actions pull-request checks for backend Ruff/Pytest and frontend type-check/lint/tests using the selected commands. Configure required status checks, PR-only merge, at least one non-author review, and protection against direct pushes and force-pushes to `main`. Do not grant secrets to untrusted PR code; do not execute submitted code in CI.
- **Dependencies:** Week 3 check commands and repository access.
- **Deliverables:** Passing baseline CI and documented branch-protection/check names.
- **Acceptance:** A normal PR reports every required check; a failing check blocks merge; a PR without independent approval cannot merge; CI runs no user-provided source or scripts.
- **Integration checkpoint:** Review the contract, toolchain, and protected-branch setup with all six members. Resolve blockers before feature work.

## Phase 2 — Backend foundation and deterministic analysis (Weeks 5–8)

### Week 5 — Minimal PostgreSQL schema and migrations

- **Primary:** Member 2. **Backup:** Member 6.
- **Tasks:** Implement the approved minimal persistence model: authenticated user reference, analysis metadata, deterministic findings, and AI suggestions. Do not create projects/grouping or source-snapshot tables. Store no raw source, prompts, tokens, or provider credentials. Add 30-day expiry/deletion behavior and transaction boundaries.
- **Dependencies:** Weeks 1–3 identity, schema, migration, and local setup decisions.
- **Deliverables:** Initial migration, persistence interfaces, and schema/privacy notes.
- **Acceptance:** Fresh database setup and migration rollback/forward procedure are documented; relational ownership and analysis-child relationships are covered by tests; source text and credentials are absent from persisted records.

### Week 6 — Authentication and ownership boundary

- **Primary:** Member 2. **Backup:** Member 6.
- **Tasks:** Integrate the approved Google OIDC identity flow and browser session protections. Establish a backend principal dependency, approved CSRF protection, secure cookie settings, strict CORS, and owner-scoped repository/service methods. Keep GitHub authorization separate from sign-in.
- **Dependencies:** Approved Google OIDC design, environment configuration, and Week 5 user identity mapping.
- **Deliverables:** Authentication boundary for protected analysis/history routes and security configuration documentation.
- **Acceptance:** Unauthenticated requests receive `401`; cross-user access to a seeded analysis is denied without disclosing its existence; session/CSRF/CORS tests pass; credentials are not exposed to the frontend bundle or logs.

#### Authentication runtime configuration prerequisite

Before implementing Week 6 routes, compose the existing Google OIDC, transaction, session, and CSRF services through the FastAPI application lifespan. Configure `PROOFTEST_FRONTEND_ORIGINS`, `PROOFTEST_PKCE_FERNET_KEYS`, `PROOFTEST_CSRF_CURRENT_KEY_ID`, `PROOFTEST_CSRF_KEYS_JSON`, and `PROOFTEST_CSRF_PREVIOUS_VALID_UNTIL_JSON` from persistent environment-provisioned values. Keep the active CSRF key current and allow previous-key validity for no more than 12 hours. PKCE Fernet keys are ordered current-first with older decryption keys retained until outstanding 10-minute transactions expire. `DATABASE_URL` and `GOOGLE_OIDC_CLIENT_ID`, `GOOGLE_OIDC_CLIENT_SECRET`, and `GOOGLE_OIDC_REDIRECT_URI` are also required to compose the runtime. See `SECURITY_DESIGN.md` and `.env.example` for formats, generation, and rotation.

- **Startup behavior:** Validate configuration and construct one engine/provider/service set per application lifespan; do not connect to PostgreSQL or make Google requests merely to import the module or construct the app. Close the provider and dispose the engine at shutdown. Missing or invalid runtime configuration fails startup with a safe diagnostic.
- **Acceptance:** Deterministic tests cover valid/invalid key rings and Origins, stable keys across app recreation, secret redaction, app construction without network/database activity, dependency injection, lifespan cleanup, and health/auth-service regressions. This prerequisite does not add authentication routes, cookies, user provisioning, or migrations.

### Week 7 — Static Python AST analyzer

- **Primary:** Member 3. **Backup:** Member 5.
- **Tasks:** Implement bounded parsing of one UTF-8 `.py` file; produce stable deterministic findings and source locations; return safe parse errors. Never import, evaluate, or execute input. Add malformed syntax, encoding, empty, and boundary fixtures.
- **Dependencies:** Week 2 finding contract and Week 3 test conventions.
- **Deliverables:** AST analysis interface, findings model, and unit/regression tests.
- **Acceptance:** Valid supported fixtures produce stable locations; malformed/unsupported inputs yield documented errors; tests demonstrate that input is never imported or executed; size/line and time-bound behavior is testable.

### Week 8 — Ruff static-analysis adapter and checkpoint

- **Primary:** Member 3. **Backup:** Member 2.
- **Tasks:** Add Ruff checks behind the analysis interface using controlled project configuration. Normalize Ruff and AST output to the approved finding model, preserving deterministic origin/rule provenance. Add process timeout and bounded output; do not allow repository configuration or hooks to alter security policy.
- **Dependencies:** Week 7 analyzer and Week 2 finding contract.
- **Deliverables:** Combined AST/Ruff analyzer and golden fixtures for representative source.
- **Acceptance:** Same input yields stable findings; Ruff completes within its provisional five-second bound or returns a safe timeout; at least one fixture verifies AST and Ruff findings remain distinguishable.
- **Integration checkpoint:** Member 2 integrates the analyzer interface; Member 5 runs unit/regression checks; affected owners approve any contract changes before merge.

## Phase 3 — Synchronous API, persistence, and frontend (Weeks 9–12)

### Week 9 — Synchronous analysis API

- **Primary:** Member 2. **Backup:** Member 3.
- **Tasks:** Implement the versioned request validation and synchronous analysis service orchestration: validate one source form, establish principal/authorization, call static analysis, persist approved outputs, and return `201` in the frozen contract. Keep routes thin and use explicit module interfaces.
- **Dependencies:** Weeks 2, 5–8 contracts, persistence, and analyzer.
- **Deliverables:** Authenticated text-input analysis endpoint and generated/updated API documentation.
- **Acceptance:** Valid bounded input returns the agreed response within the provisional 20-second total deadline; invalid and oversized input returns the agreed stable status/code; static findings persist without source text.

### Week 10 — Analysis history, retrieval, and deletion

- **Primary:** Member 2. **Backup:** Member 5.
- **Tasks:** Implement owner-filtered history listing, retrieval by ID, deletion, child-record cleanup, and 30-day retention/expiry handling. Add query bounds and stable ordering.
- **Dependencies:** Week 5 schema and Week 6 owner boundary; Week 2 list contract.
- **Deliverables:** History API and retention/deletion behavior.
- **Acceptance:** A user can list/retrieve/delete only their own records; delete removes findings and suggestions; records past the approved 30-day retention are not returned; list results obey documented page limits.

### Week 11 — Provisional limits and safe API failure behavior (Milestone 9 implementation)

- **Primary:** Member 2. **Backup:** Member 6.
- **Tasks:** Enforce the approved body/source/line limits, per-user request rate, concurrency, result count/size, request deadline, and safe error mapping. Keep static analysis available when AI is disabled or quota-exhausted. Sanitize logs and user-controlled error text. Per-user request quotas and failed-attempt accounting are implemented in Milestone 9; AI quotas remain Part 3 work.
- **Dependencies:** Week 2 error contract; Week 9 API; Week 10 identity and persistence.
- **Deliverables:** Limits enforcement, operational configuration names, and boundary tests.
- **Acceptance:** Requests beyond the 320 KiB body, 256 KiB source, 10,000-line, 100-finding, or 256 KiB result limits are safely rejected/truncated according to the contract; rolling-minute or UTC-daily quota violations return `429 rate_limit_exceeded`; a request made while the user's analysis is already processing returns `409 analysis_already_active`; no raw source/secret appears in captured logs.

### Week 12 — Backend vertical-slice checkpoint

- **Primary:** Member 5. **Backup:** Member 2.
- **Tasks:** Run API, persistence, auth, deletion, and static-analysis integration suites against the local development environment. Review security cases for ownership, malicious source text, parser timeouts, and data retention. Fix contract drift before frontend integration.
- **Dependencies:** Weeks 5–11 merged to `main`.
- **Deliverables:** Backend checkpoint report, regression suite, and approved end-to-end contract.
- **Acceptance:** All required backend CI checks pass; user A cannot access user B's history; text analysis survives backend restart through persisted results; delete and expiry behavior are evidenced; no source execution occurs.
- **Integration checkpoint:** All six review one backend flow from request through analysis, persistence, and response. Freeze changes to the shared API for the next frontend phase except through the interface gate.

## Phase 4 — Frontend and GitHub read-only source (Weeks 13–16)

### Week 13 — Frontend source submission and authentication flow

- **Primary:** Member 1. **Backup:** Member 2.
- **Tasks:** Build the React/TypeScript single-file text form, authenticated session handling, file/size validation, submit/loading states, and API client against the frozen contract. Do not put provider secrets or tokens in browser storage.
- **Dependencies:** Weeks 2, 3, 6, 9, and 11.
- **Deliverables:** Text-source submission screen and typed API client.
- **Acceptance:** User can submit a valid `.py` file under limits; invalid file/oversized input is rejected before submission and by the backend; session expiry and API errors display safe actionable messages.

### Week 14 — Findings, suggestions, and history UI

- **Primary:** Member 1. **Backup:** Member 5.
- **Tasks:** Present deterministic findings separately from advisory suggestions; show path/line provenance, history list/detail, deletion confirmation, empty/loading/error states, and accessible keyboard/screen-reader labels. Keep AI opt-in unchecked by default and show its data notice before it can be enabled.
- **Dependencies:** Weeks 2, 10, and 13. Gemini calls remain disabled until its adapter and safety checks are integrated.
- **Deliverables:** Analysis result and history screens with responsive error states.
- **Acceptance:** UI labels all AI content advisory and all static results with deterministic provenance; default AI choice is off; history deletion removes the item after API success; frontend tests cover success, empty, validation, and error states.

### Week 15 — GitHub read-only authorization and file retrieval

- **Primary:** Member 2. **Backup:** Member 6.
- **Tasks:** Implement the approved GitHub authorization integration with read-only selected-repository access, token storage only server-side, revocation, exact repository/ref/path selection, safe path validation, one-file fetch, and five-second request timeout. No write scopes, clone/archive, recursive scan, or webhook.
- **Dependencies:** Week 1 GitHub mechanism decision; Week 6 identity; Week 11 limits; Week 2 source contract.
- **Deliverables:** GitHub adapter and authorization flow behind the same analysis input interface.
- **Acceptance:** Only an authorized selected repository/path can be fetched; a path traversal attempt, unsupported file, inaccessible repo, or oversized file is rejected safely; tokens are redacted and revocable; fetched source is not persisted.

### Week 16 — Frontend/backend integration checkpoint

- **Primary:** Member 1. **Backup:** Member 5.
- **Tasks:** Integrate text and GitHub source selection with analysis/history APIs. Verify responsive behavior, accessible result presentation, auth expiry, loading/timeout, deletion, and confirmation before external source access. Resolve any schema/client drift through the interface gate.
- **Dependencies:** Weeks 13–15.
- **Deliverables:** Integrated frontend/backend walkthrough and end-to-end tests using non-sensitive fixtures.
- **Acceptance:** A user can complete the full text-source flow, and the selected GitHub path flow if its authorization decision is complete; history and ownership controls work from the UI; all frontend/backend checks pass.
- **Integration checkpoint:** Freeze UI-facing response types before Gemini integration; API, frontend, and QA owners approve the provenance and opt-in behavior.

## Phase 5 — Optional Gemini and LangGraph assistance (Weeks 17–20)

### Week 17 — Gemini adapter, opt-in, and privacy controls

- **Primary:** Member 4. **Backup:** Member 6.
- **Tasks:** Add a backend-only Gemini adapter using the approved model. Enforce explicit opt-in/default-off, notice, one call, context minimization, high-confidence secret blocking/redaction, 8,000 input/800 output token ceilings, eight-second timeout, and app-level daily/global/monthly quotas. Keep secrets in the approved server-side secret store.
- **Dependencies:** Week 1 model/rate-card and secret-store decisions; Weeks 2 and 14 AI contract and UI notice; Week 11 rate-limit foundation.
- **Deliverables:** Isolated provider adapter, privacy notice configuration, quota metering, and mock-based tests.
- **Acceptance:** With opt-in off there are zero Gemini calls; high-confidence credential fixtures are not sent; quota/spend cap prevents new calls; no token/source/prompt is logged; provider timeout returns a static result.

### Week 18 — Bounded LangGraph workflow and provenance

- **Primary:** Member 4. **Backup:** Member 2.
- **Tasks:** Define the smallest LangGraph flow: receive selected normalized findings and allowed source context, call Gemini once, validate structured output, and emit advisory suggestions only. Add explicit tool allowlist (no execution or mutation tools), step/time/token bounds, and controlled prompt/data separation.
- **Dependencies:** Week 17 adapter, Week 8 finding provenance, Week 2 output contract.
- **Deliverables:** Bounded graph interface and validated suggestion model.
- **Acceptance:** Graph completes in the eight-second provider bound plus application overhead; malformed or prompt-injected responses are rejected or safely omitted; model output cannot create deterministic findings, invoke arbitrary tools, write to GitHub, or mutate persistence.

### Week 19 — Optional AI integration and graceful fallback

- **Primary:** Member 4. **Backup:** Member 1.
- **Tasks:** Integrate the opt-in graph into the synchronous analysis path and frontend. Preserve static-only results when the user declines AI, provider fails, model output is invalid, or quota is exhausted. Persist only validated user-visible advisory suggestions under the 30-day policy.
- **Dependencies:** Weeks 10, 14, 16–18.
- **Deliverables:** Full optional AI path from disclosure through saved/retrieved suggestions.
- **Acceptance:** At least one end-to-end fixture demonstrates opt-in and advisory display; opt-out produces no provider call; timeout/invalid-output/quota cases return deterministic findings without failing the analysis; suggestions are retrievable and deleted with the analysis.

### Week 20 — AI safety, cost, and integration checkpoint

- **Primary:** Member 5. **Backup:** Member 4.
- **Tasks:** Test prompt injection in code/comments/README context, secret-exfiltration attempts, output validation, provider errors, opt-out, token/call limits, and spend-ceiling behavior with mocks/non-sensitive fixtures. Review that AST/Ruff remains separate from AI suggestions.
- **Dependencies:** Weeks 17–19.
- **Deliverables:** AI/security test evidence and integrated checkpoint report.
- **Acceptance:** All prompt-injection and quota regression cases pass; no live Gemini calls in standard CI; static-only path remains available at exhausted quota; all six accept remaining risks or send fixes through PR review.
- **Integration checkpoint:** Release candidate API and result schema are frozen. Any changes require the interface gate and owner review.

## Phase 6 — Hardening, deployment readiness, and demonstration (Weeks 21–24)

### Week 21 — System security and operational review

- **Primary:** Member 6. **Backup:** Member 5.
- **Tasks:** Review HTTPS/CORS/session configuration, secret handling, GitHub scopes/revocation, log redaction, retention/deletion, input/path limits, dependency/image provenance, and absence of user-code execution. Select the smallest suitable AWS service plan only after cost, access, and rollback review; no provisioning before plan approval.
- **Dependencies:** Integrated Week 20 release candidate; AWS choices and cost/rollback approval.
- **Deliverables:** Security review checklist/results, operational risk list, and approved AWS deployment plan or documented blocker.
- **Acceptance:** All high-severity review findings are fixed or explicitly block release; no secret is present in repository/log fixtures; AWS plan names services, owners, budget, access controls, rollback, and teardown before any resource is created.

### Week 22 — Full regression and resource-bound verification

- **Primary:** Member 5. **Backup:** Member 3.
- **Tasks:** Run the complete backend/frontend suite and boundary regressions for 320 KiB request, 256 KiB/10,000-line source, five-second AST/Ruff and GitHub bounds, 20-second request deadline, finding/response limits, auth isolation, 30-day retention, and AI quotas. Exercise malformed and adversarial source as data only; do not run it.
- **Dependencies:** Week 21 review and merged fixes.
- **Deliverables:** Release regression report with exact check commands/results and known limitations.
- **Acceptance:** All required CI checks pass; each provisional limit has a boundary test; no unexpected outbound Gemini/GitHub/AWS call occurs in standard test runs; zero untrusted source execution is observed.

### Week 23 — Staging deployment and demo rehearsal

- **Primary:** Member 6. **Backup:** Member 2.
- **Tasks:** If the Week 21 AWS plan is approved, deploy the candidate to the approved staging environment using least-privilege secrets and a rollback procedure. If it is not approved, do not provision; rehearse in the documented local environment and record AWS deployment as a release limitation. Prepare seeded non-sensitive demo data and rehearse both static-only and opt-in AI paths.
- **Dependencies:** Week 21 signed-off deployment plan; Week 22 passing regression; documented setup and environment variable names.
- **Deliverables:** Staging smoke-test evidence (or documented no-provisioning blocker), demo script, rollback/teardown steps, and issue list.
- **Acceptance:** If staged, health and authenticated analysis/history smoke checks pass and rollback is demonstrated; if not staged, the team has a reproducible local demo and does not claim AWS deployment. Demo uses no real user source or credentials.

### Week 24 — MVP demonstration and acceptance review

- **Primary:** Member 5. **Backup:** Member 1. All six participate in the final review.
- **Tasks:** Demonstrate authenticated single-file submission, deterministic AST/Ruff findings with locations, history/retrieval/deletion and retention behavior, optional AI disclosure/opt-in/advisory output and graceful fallback, plus GitHub read-only single-file input if enabled. Show limits and security evidence. Explicitly show that code/tests are not executed and GitHub is never written.
- **Dependencies:** Weeks 1–23 complete; all release-blocking findings resolved; independent PR reviews and CI green.
- **Deliverables:** Recorded demo checklist, final acceptance results, known-limitations list, operations handoff, and six-member decision on whether MVP acceptance criteria are met.
- **Acceptance:** Every applicable criterion in `MVP_DECISIONS.md` is demonstrated with evidence; all required CI checks pass; at least one non-author reviewer approved each merged PR; no open high-severity security issue; the team records accepted limitations and release decision. If any criterion fails, label the demo a preview rather than an accepted MVP.
- **Integration checkpoint:** Final end-to-end review across frontend, API, persistence, analysis, AI, security, CI, and deployment readiness.

## Cross-phase integration and review rules

1. **One contract owner:** Member 2 owns API/database contract coordination; the affected module owner signs off on its fields. Member 1 signs off on frontend consumption; Member 5 verifies testability.
2. **Contract before parallel code:** Merge the schema/API contract PR before backend, frontend, or provider adapters implement against it. Do not rely on chat-only decisions.
3. **Weekly PR discipline:** Keep PRs small and focused. Every PR names task, contract/security/data impact, exact tests/checks and results, and documentation updates. Require one non-author review plus affected-owner review for shared boundaries. Merge only after required GitHub Actions checks pass.
4. **Integration cadence:** Integrate weekly; hold explicit cross-team checkpoints at Weeks 4, 8, 12, 16, 20, and 24. At each checkpoint, exercise one end-to-end path, review API/schema drift, record blockers, and assign a single owner/date per blocker.
5. **No direct-to-main work:** Branch from latest `main`; no direct commits, force-pushes, or unreviewed interface changes. Update branch protection when required-check names change.
6. **No execution escape hatch:** Pytest may test ProofTest AI code using non-sensitive fixtures, but no test may execute submitted source on the host or add a Docker execution service to this MVP.

## Risks and mitigations

| Risk | Impact | Mitigation / trigger |
| --- | --- | --- |
| Identity, GitHub, migration, or frontend test-tool choice slips | Blocks dependent work or causes incompatible implementations | Resolve/assign in Week 1; keep text-only path moving; defer GitHub if its auth decision is not ready by Week 15. |
| API/schema drift across six parallel contributors | Integration rework and broken frontend/backend builds | Contract PR and interface gate in Week 2; explicit weekly integration; consumer work begins after contract merge. |
| Gemini sends private source or leaks a secret | User data disclosure | Default off, explicit notice/opt-in, context minimization, secret blocking, no source logs, static-only fallback, security review before enablement. |
| Prompt injection or malformed model output | Unsafe or misleading recommendations | Treat repository text/output as untrusted, no privileged tools, strict structured validation, adversarial fixtures, suggestions always advisory. |
| Input causes excessive CPU, memory, latency, GitHub traffic, or model spend | Availability/cost overrun | Enforce provisional limits at each boundary, fail closed for AI spend, test edge values, disable AI independently of static analysis. |
| GitHub permission scope is too broad or path handling is unsafe | Unauthorized repository access or data exposure | Read-only selected-repository access, exact path validation, one file only, token server-side/revocable, no archive/clone/write-back. |
| Student availability or one-owner bottleneck delays integration | Missed milestones and unreviewed changes | Use named backups from the ownership table, small PRs, weekly checkpoint; re-sequence optional GitHub/AI work rather than skip QA/security. |
| AWS plan or cost approval is delayed | No cloud deployment by Week 23 | Do not provision without approved plan; keep a reproducible local demo, record deployment as limitation, and avoid claiming release readiness. |
| Scope creep toward whole-repository scans or test execution | Security risk and schedule expansion | Treat `MVP_DECISIONS.md` exclusions as a gate; require all-six review for material scope changes; defer Docker execution entirely. |

## Week-by-week summary

| Week | Milestone | Primary / backup |
| --- | --- | --- |
| 1 | Technical prerequisites and risk register | M2 / M6 |
| 2 | API and data contract freeze | M2 / M1 |
| 3 | Repo conventions and local-check baseline | M6 / M2 |
| 4 | CI and `main` protection checkpoint | M6 / M5 |
| 5 | PostgreSQL schema and migrations | M2 / M6 |
| 6 | Authentication and ownership boundary | M2 / M6 |
| 7 | Static AST analyzer | M3 / M5 |
| 8 | Ruff adapter and analysis checkpoint | M3 / M2 |
| 9 | Synchronous analysis API | M2 / M3 |
| 10 | History, retrieval, deletion, retention | M2 / M5 |
| 11 | Resource limits and safe failures | M2 / M6 |
| 12 | Backend vertical-slice checkpoint | M5 / M2 |
| 13 | Frontend source form and auth flow | M1 / M2 |
| 14 | Results, suggestions, and history UI | M1 / M5 |
| 15 | GitHub read-only file retrieval | M2 / M6 |
| 16 | Frontend/backend integration checkpoint | M1 / M5 |
| 17 | Gemini adapter, opt-in, and privacy controls | M4 / M6 |
| 18 | Bounded LangGraph workflow | M4 / M2 |
| 19 | Optional AI end-to-end integration | M4 / M1 |
| 20 | AI safety and cost checkpoint | M5 / M4 |
| 21 | Security and operational review | M6 / M5 |
| 22 | Regression and resource-bound verification | M5 / M3 |
| 23 | Staging deployment or local rehearsal | M6 / M2 |
| 24 | MVP demonstration and acceptance review | M5 / M1 |

## First development tasks

1. **Member 2 with Member 6 as backup:** Convene the Week 1 technical-prerequisite review; assign owners/dates for Google OIDC configuration/integration, GitHub authorization, frontend test tooling, Gemini model/rates, and AWS service/cost plan.
2. **Member 2 with Member 1 as backup:** Draft the Week 2 API/schema contract from `MVP_DECISIONS.md`, including the owner-filtered history list endpoint, synchronous `201` response, source-vs-AI provenance, error cases, and retention behavior.
3. **Member 6 with Member 5 as backup:** Prepare the CI/branch-protection checklist and exact commands after Week 3 tool choices; do not expose secrets to PRs.
4. **All six:** Confirm the approved scope and no-execution boundary remain unchanged; surface blockers before feature branches begin.

These are planning assignments only. Do not start implementation until the team reviews this roadmap and resolves the Week 1 prerequisites.
