# Progress

## Done
- 2026-12-28: Reproduced mixed database and application clock skew. Successful completion, retention and report generation now use database time. History and exports bound reversed legacy timestamps without updating stored records. The full backend suite passed (576 tests, one Starlette warning). Re-exported a saved seven-finding analysis and checked PDF, HTML, JSON and SARIF, including SARIF schema validation.
- 2026-12-28: [Local regression results](TESTING_REPORT.md) total 714 passes across backend (545), PostgreSQL modules (22), frontend (141) and Chromium (6). Windows PDF tests passed.
- 2026-12-28: Successful analysis and report requests renew the 30-minute idle expiry within the 12-hour absolute limit. CSRF bootstrap, logout and rejected requests do not renew it. Auth, analysis and report tests passed (300 tests, one Starlette deprecation warning) with an isolated pytest temporary directory. Ruff lint and formatting passed for backend and tests.
- React/TypeScript/Vite frontend and FastAPI/Python backend are present.
- Core local MVP functionality is implemented: Google OIDC authentication and secure sessions, authenticated static Python analysis, owner-scoped analysis history, deletion, and four report formats.
- Static analysis uses Python AST and Ruff without executing submitted source. The local workflow accepts one pasted Python file and persists results without retaining completed source.
- The full authenticated Playwright E2E runner completed successfully using synthetic users and sessions. This verifies the local authenticated workflow; it does not verify a real Google OAuth callback.
- Frontend tests passed (141), along with type checking and a temporary production build.
- Milestone 6A security/export remediation was reported complete: PDF worker environment minimization, removal of database-derived finding IDs from exports, source-leakage and route-security coverage, worker lifecycle/concurrency coverage, and UTF-8 corrections.
- Public-page real-browser verification was reported at 1440x900, 1366x768, 1280x800, 768x1024, and 390x844. The audited public pages had no horizontal overflow or uncaught browser errors; protected pages redirected unauthenticated users.
- PostgreSQL modules passed all 22 tests against the dedicated test target.
- Ruff analysis tests were reported as 24 passed.
- PostgreSQL cleanup fix is implemented and verified on the user's Windows machine: `test_postgres_history_owner_scope_and_delete_cascades` passed twice (1 passed in 0.99 seconds, then 1 passed in 0.83 seconds); both exit codes were 0.
- Previous full backend regression: 404 passed, 1 skipped, 1 warning; exit code 0. This result predates the cleanup change.
- Verified local test database revision `20261221_0003` on port 5433. No migration was needed.

## Phase 3B local verification

- The migration task uses a separate family, image repository and database secret. Alembic no longer initializes the web authentication settings. Terraform validation is local only. AWS IAM validation, independent reviewer controls and a fresh plan remain outstanding.
- The approved upgrade of the existing WSL application database from `20261112_0002` to `20261221_0003` added both session indexes. Health, readiness and the login page returned 200. PostgreSQL integration tests used only the separate test database.

## Phase 3C local workflow checks

- Both enablement flags belong at repository scope and remain unset or false until approval. The deployment verifier checks the latest matching manual run, its exact attempt, migration job and ECS exit step before requesting AWS credentials. Missing or incomplete evidence blocks release.
- Local verification passed 55 focused tests and 588 tests including those focused checks with both PostgreSQL modules excluded. YAML parsing and Bash syntax checks passed for both workflows. GitHub settings, real workflow execution and independent production approvals remain unverified by these tests.

## In progress
- CI passed for the December 22 base commit, including Docker build and readiness. The local renewal patch awaits CI. Deployment and migration workflows have separate local environment names. Independent reviewer protection and migration-role permissions remain open.
- Bounded repository cleanup for expired terminal analyses, AI usage ledger rows, expired/revoked sessions, and expired/consumed OIDC transactions is implemented and invoked by a FastAPI lifespan-managed background loop. The loop runs at a validated configurable interval (default one hour), uses a validated configurable batch size (default 100, maximum 500), bounds each operation to five batches per cycle, isolates failures, and waits for in-flight work before engine disposal. Migration `20261221_0003` adds session retention indexes and is verified on the local test database. Backup-retention behavior remains pending.
- Production secret delivery, deployment architecture, monitoring, rollback, and incident-response ownership remain pending. The project is not production-ready.

## Next
- Repeat Google sign-in with the persistent development database.
- Define the applicable backup deletion policy and decide whether deployment needs a dedicated scheduler or worker beyond the app-process loop.
- Approve and implement production deployment, secret management, monitoring, and rollback controls before any production release.

## Known limitations
- The Ruff-dependent test can skip when the virtual environment's `Scripts` directory is not on `PATH`; activate the venv or prepend that directory.
- The user reported no issues with temporary sign-in. Provider login with persistent storage remains unconfirmed. Synthetic invalid-state handling returned the expected rejection, and the full synthetic authenticated E2E workflow passed.
- Expired records have retention timestamps and are excluded from normal retrieval after expiry. Physical cleanup runs only while an application process is alive; deployment-level uptime guarantees and backup deletion timing are not established.
- Orphaned `ai_usage_calls` rows from runs before the cleanup fix may remain in the dedicated test database; no cleanup of those historical rows has been performed or approved.

## Decisions
- PostgreSQL integration fixtures use `PROOFTEST_TEST_DATABASE_URL`, require a pre-migrated disposable database, and do not run migrations.
- The analysis test cleanup must preserve the nulling assertion and delete only UUID-scoped test records.
- Product proposals remain subject to team approval; do not infer future feature authorization.
- Future proposals such as uploads, GitHub/VS Code integration, multi-language execution, test execution, coverage, cloud sandbox infrastructure, and public deployment/domain/OAuth work remain outside the approved Milestone 6C scope and require team approval.

## Historical Phase 2 CI stabilization
- Formatted only the four Ruff-reported files; `ruff check` and `ruff format --check` pass for them.
- The four local PDF 503 cases share a supervised-worker failure: `PermissionError: [Errno 13] Permission denied` opening the worker output in the Windows user Temp directory. Direct ReportLab generation succeeds. No application fix was justified; verify these cases on Linux CI.
- CI now defines a disposable PostgreSQL 16 container on loopback port 5433, migrates only its dedicated `prooftest_test` database, and runs PostgreSQL tests with `PROOFTEST_TEST_DATABASE_URL` scoped to the backend job. Docker is unavailable on this local machine, so PostgreSQL test execution remains pending in GitHub Actions.
- The Phase 1 workflow review was static because local YAML/actionlint tooling was unavailable at that time; no deployment was enabled.

## Historical Phase 2 production repository preparation
- Added a Fargate task-definition template and a standard-library renderer that validates production HTTPS origins/callback, ECR image/account, execution-role ARN, and Secrets Manager ARN references before any workflow assumes AWS credentials. Secret values are not read by the renderer.
- Updated the manual ECS deployment workflow to require false-by-default confirmations, `AWS_DEPLOY_ENABLED`, successful CI and Alembic migration runs for the exact commit, and the protected `production` Environment. It uses run-unique ECR tags for immutable repositories, updates ECS, then publishes hashed frontend assets before `index.html` and invalidates CloudFront.
- Added a separately gated, false-by-default one-off ECS migration workflow using a distinct migration role and private subnets with public IP assignment disabled. It checks the task container exit code and does not update the ECS service.
- Extended CI's container job to start the built image with disposable SQLite and dummy authentication settings, then check `/health` and `/ready`; this runs on the next CI execution for the updated commit.
- Production PostgreSQL settings now fail startup validation unless the URL requires `sslmode=verify-full` and points to the AWS RDS CA bundle included in the runtime image. Migration task rendering omits Google OAuth credentials and uses a separate ECS execution role.
- Documented role permission boundaries, runtime secret references, private network rules, no-NAT Google OIDC egress blocker, GoDaddy DNS/certificate prerequisites, one-task/Single-AZ availability trade-off, health checks, backups, and rollback.
- Focused validation: renderer/deployment-template and authentication runtime tests passed (72); Ruff lint, format, and Python syntax checks passed. actionlint v1.7.12 passed on CI and both production workflows, and all external action references use full SHA pins. Docker is unavailable locally, so the updated image build was not run. No AWS workflow was run.

## Local multilingual workspace

- Added a single-page workflow, technology and transparency sections, account activity, workspace navigation and a device-local language preference.
- Added seven-language paste/upload, plain-language finding examples, reviewable draft edits, optional on-device model assistance, rechecks, source downloads and code PDFs. Previous saved reports retain their existing formats.
- Local verification included 594 backend tests excluding the two PostgreSQL modules, 144 frontend tests, TypeScript, Vite production build, Ruff lint and formatting. Authenticated Playwright exercised a JavaScript upload, strict equality proposal, recheck, source bytes, PDF signature, saved JSON export, interactive workflow, account activity and Java preference alongside Python and authentication checks.
- Real model output, PDF glyph coverage and deployment remain unverified. PDF generation loads large chunks on demand. See ASSUMPTIONS.md for coverage limits and hosting prerequisites.

## Seven-file browser verification

Authenticated test sessions on the isolated PostgreSQL test database exercised all seven sample uploads, explanation and example display, original/draft comparison, rechecks with zero remaining findings, corrected source and code PDF downloads, four report formats, and both history records per sample. Reviewed extracted PDF text and per-format rule identifiers. Updated missing-brace, semicolon and TypeScript explanations. Verified a 2 MiB JavaScript comment upload and rejection of one extra byte. The 50,000-line and byte bounds are independent. The raw body cap includes worst-case escaped JSON plus envelope overhead. Existing parser timeouts remain in force.

Manual name and contact email save, reload and clear passed in the browser. Profile preferences persist on the device across sign-out. No changes to Google scopes. Final checks passed with 595 backend tests excluding two PostgreSQL modules, 144 frontend tests, authenticated Playwright, typecheck, build and Ruff. Isolated the PDF cleanup tests from concurrent report exports.

## Google profile and Chrome readiness

Added optional Google display name and verified email for newly authenticated sessions and a separate action to copy them into device preferences. Google callback tests used signed fixture tokens. Live Google consent remains unverified. Login layout passed authenticated browser suite checks at 375 and 1280 pixels.

In isolated installed Chrome 159 test profiles all seven sample files returned unavailable from LanguageModel.availability() before and after retry. No model output was generated or scored. Rule-based explanations and rechecks passed. AI now requests review of the original source, checks model availability and input size, and labels the fallback. No alternate model was used. Final verification included 600 backend tests excluding the two PostgreSQL modules, 144 frontend tests, authenticated Playwright with temporary Chrome configuration, TypeScript, Vite build and Ruff.

## Opt-in hosted review

Added Gemini 3.1 Flash-Lite backend review with consent, automatic static reanalysis, and a preview before replacing a draft. No external requests were made with user code. Tests used synthetic Gemini responses across seven languages, with real static checks, and mocked HTTP failure paths. Backend 614 passed excluding two PostgreSQL modules, frontend 145 passed, typecheck, build and Ruff passed. Live provider quality, credentials, and production billing remain unverified. See API_CONTRACTS.md for setup.

## Live Gemini sample verification

Real Gemini calls through the FastAPI review route used isolated test accounts and in-memory SQLite. Ten attempts produced nine successful reviews and one Go timeout. Go passed on a new analysis. Refined equality prompts after an unhelpful TypeScript example and repeated both comparison samples. All seven final corrections matched expected files after trimming outer whitespace, with zero remaining findings and no truncated or incomplete checks. Timeout feedback now explains how to request a new review. No generated source was executed. Browser rendering and production quotas were outside this live check.

## Local project review update
Added a landing sample, recent dashboard metrics, Monaco and plain editors, bounded ZIP browsing, local requirement tracing and opt-in Gemini requirement review.
Frontend npm test passed 157 checks. npm run typecheck and npm run build passed with the existing large chunk warning including the lazy editor. python -m pytest tests/test_analyses.py -q passed 96 checks with a Starlette deprecation warning. Ruff passed on the changed Python modules. Isolated Playwright Chrome smoke checks with FastAPI TestClient and temporary SQLite passed for all seven languages including mobile layout, ZIP switching, editor input, requirement review and project return. Real cloud requirement review was exercised on Python only. An initial 503 was followed by a successful retry. No deployment.
Local test planning and Monaco comparison added. npm test 161 passed, npm run typecheck and npm run build passed with large chunk warnings. Isolated Chrome checked comparison highlights, draft switching, editable plans and JSON downloads for all seven fixture languages. No submitted code was run.
Local Python execution prototype. PROOFTEST_SANDBOX_TESTS=1 pytest tests/test_analyses.py tests/test_local_python.py tests/test_api_schemas.py passed 143 including 14 Docker tests. Isolated Chrome with FastAPI TestClient and real Docker verified pass/mismatch, draft invalidation, JSON download and 3/3 discount boundaries. Frontend 161 tests, typecheck and build passed. See EXECUTION_PROPOSAL.md before use.
Python repair tested in isolated Chrome with real Gemini and Docker (4/5 to 5/5), then controlled proposals and real Docker (0/3 to 3/3 in three rounds). Verified download hash and previous repair availability. Frontend npm test 169 passed, typecheck and build passed with chunk warning. With PROOFTEST_SANDBOX_TESTS=1, pytest tests/test_analyses.py tests/test_local_python.py tests/test_api_schemas.py passed 148 with Starlette deprecation warning.
Local multi-language verification added. With PROOFTEST_SANDBOX_TESTS=1 the analysis, API schema, Python and multilingual sandbox test files passed 162 tests. Frontend 175 passed including simulated three-round regressions for each additional runtime. TypeScript and build passed with chunk warning. Isolated Chrome with FastAPI TestClient, real Gemini and Docker verified Java, C, C++, Go, JavaScript and TypeScript discount samples from 2/3 to 3/3 in one accepted round each after prompt revision, including source and verification JSON hash checks. TypeScript reran separately after local capacity throttling. Public execution remains disabled.
Disabled independent worker path added. PROOFTEST_SANDBOX_TESTS=1 python -m pytest tests/test_sandbox_worker.py tests/test_analyses.py tests/test_local_languages.py tests/test_local_python.py tests/test_api_schemas.py -q --tb=short passed 197 on rerun after one C++ timeout, unchanged limits. Linux worker checks passed 4. npm test passed 175 and npm run build passed with chunk warning. Seven standalone Kata acceptance tests skipped without a dedicated host. No public VM isolation claim. See SANDBOX_WORKER.md.
Modal SDK 1.7.1 optional adapter tested with real disposable VMs on Starter. All seven languages passed isolated UID/socket checks and stdin execution in separate VM runs after fixing image ID and guest kernel checks. C retried after app creation throttling using a shared ephemeral app for C and Go. Zero active sandboxes observed after testing. Local suite 211 passed, 14 provider tests skipped in that run. Separate Linux checks 4 passed. Dedicated Kata and full SSH-to-Modal application flow remain unverified. No deployment.
Isolated Chrome with authenticated FastAPI test sessions, a separate local worker process, real Gemini and Modal VMs verified seven discount samples (2/3 to 3/3, first round). All 21 source, JSON and PDF artifacts checked. Three-case mean 27.29 seconds across 14 batches. Python and C++ also passed the reusable development transport test. C++ explanation changed to report observed comparison and outputs. Backend suite 218 passed, 14 separately gated tests skipped. Linux admission 4 passed. Frontend 176 passed and build passed with chunk warning. Production SSH and login untested.

## Neon compatibility

Added Neon URL handling, verified TLS, bounded application pooling, direct migration validation
and a read-only preflight. Offline PostgreSQL SQL generation reached 20261221_0003.
Live Neon connectivity, role grants and application CRUD remain unverified.
No database or deployment changes.

## Neon live verification and workspace update

The production branch has the three initial migrations through 20261221_0003.
Alembic reported no schema drift. Both direct and pooled TLS checks passed.
A separate database on that branch was used for live Chrome checks. Google sign-in
was confirmed separately from the synthetic user's seven language tests.
Each successful run improved 2/3 to 3/3 with Gemini and Modal. Verified 21 repair
downloads and 28 history exports. Temporary database login disabled, local backend restored.
Earlier attempts included a C++ panel interruption, provider timeouts and a busy worker.
Ruff now ships at runtime and resolves beside the venv interpreter.
Backend 704 passed, 66 skipped. The workspace uses GitHub colors with optional review controls.
Production worker transport and load tests remain outstanding.

## Gemini and worker reliability

Gemini now has a 35 second total provider budget inside a 50 second review deadline.
Static analysis retains 20 seconds. Only pre-send connection failures are eligible for
one reconnect. Unknown results still count against the reservation. API calls to the
database on the review and test paths were moved off the event loop.
Chrome on local SQLite with synthetic identities, real Gemini and Modal passed for
JavaScript (58.71 s) and TypeScript (60.50 s), including automatic repair and downloads.
These timings are not a controlled comparison against earlier Neon results.
Backend 715 passed, 66 skipped, 4 warnings. Frontend 180 passed. Typecheck and build
passed with a bundle size warning. Local non-root image smoke checks passed.
Production SSH connectivity, real provider overload and load testing remain unverified.

## Local sandbox burst and release review
Docker Desktop opt-in tests (test_sandbox_worker, test_local_languages, test_local_python)
passed 68 with 7 dedicated-host skips. Seven bursts of 20 direct client calls
used the real worker ledger with a temporary state directory and disposable
containers. Two per burst passed, 18 per burst returned WorkerBusy. No leftover
pt-case containers. Updated stale Linux exception checks (4/4 passed).
Bounded stdout cleanup on oversized replies, rejected unsafe SSH directories,
and excluded infrastructure and nested secrets from API Docker contexts.
Backend pytest 717 passed, 67 skipped, 4 warnings. Ruff passed. Non-root API
image accepted protected fixtures and rejected a writable SSH directory.
Hold public launch. ECS config lacks isolated worker and Gemini wiring.
Validate production SSH, ingress timeouts, concurrent HTTP traffic, provider
quotas, monitoring and restore before launch.

## Sandbox queue and local HTTP load verification
Added account rotation, expiring source-free tickets, polling, cancellation and
worker-side Modal case budgets. Local Uvicorn with temporary SQLite and 20
authenticated fixture accounts held one job while 19 POSTs received 202 in
0.453 seconds. One ticket cancelled, 19 real Docker Python executions passed.
Cross-user cancellation and replay rejected. Docker-enabled queue suite 5 passed,
1 warning. Full backend 722 passed, 67 skipped, 4 warnings. Ruff, typecheck,
182 frontend tests and frontend build passed. Editor chunk size warning remains.
Live Modal billing, production SSH, multi-replica and browser load remain untested.

## Chrome acceptance with isolated Neon, Gemini and Modal
All seven discount boundary fixtures improved from 2/3 to 3/3. Chrome test
duration in seconds was Python 91.4, Java 85.1, C 86.5, C++ 81.3, Go 78.8,
JavaScript 88.7 and TypeScript 84.6. Verified queue 2 to 1, cancellation
before execution and fresh submission per language. Removed duplicate position
text. Checked Gemini explanation, example and static check presence, source
identity against tested digest, verification JSON and PDF score (21 downloads).
Local harness used synthetic sessions via FastAPI TestClient, seeded queue
occupancy, temporary Neon database with test-only grants and development Modal
transport. Temporary database removed. No production SSH or public ingress test.
Targeted backend 42 passed with 4 warnings. Frontend 182 passed, typecheck and
build passed. No Google sign-in or billing verification in this run.

## Free hosting preview preparation
Local Render Singapore blueprint at deploy/render.yaml and Dockerfile.render.
No provider changes. Creating a Blueprint can trigger its initial deployment
even with automatic updates off. Do not apply during preparation.
Host prooftest.in (GoDaddy) needs DNS verification. Resolver checks returned NXDOMAIN.
Use https://prooftest.in as Google web origin and https://prooftest.in/auth/callback
as the exact redirect only after confirming domain ownership. Keep the local client
separate. Supply the pooled Neon runtime URL and web client ID and secret via
the provider secret UI. Never supply the migration role or Modal credentials.
Two independent generated service secrets are required for CSRF and PKCE.
The preview disables sandbox and Gemini. Full launch requires a production
worker, capacity checks and a production-suitable host. Verify certificate,
login, callback, history, reports, health and readiness after authorized deployment.
Local image smoke passed without network as UID 10001. 731 backend tests passed,
67 skipped and 4 warnings. 182 frontend tests passed. No live OAuth or TLS issuance.

## Full hosting preparation and security review
Private local review only. Separate full Docker build and Render configuration,
pinned SSH host alias, dedicated runtime identity validation and remote draft/input
credential screening. Never pass Modal credentials to the API. Scoped Monaco
DOMPurify override to 3.5.2. npm audit returned zero known findings.
Backend 744 passed, 67 skipped, 4 warnings. Frontend 182 passed. Typecheck,
build, pip check, Ruff and isolated full image smoke checks passed.
No live SSH authentication, production cloud settings or deployment verified.
See FULL_HOSTING.md for open gates. No staging, commits or pushes.

## 2027-01-01 · Check workflow

Frontend check modes: separate static checks, requirement notes/text matching and opt-in sandbox case review. Added a public guest walkthrough and FAQ. Checked npm run typecheck, npm run build, npm test (two focused tests in a partial checkout) and a mocked browser workflow at 390 and 1280px. No live OAuth, sandbox, deployment or full regression run.


## GitHub sign-in
Added optional GitHub OAuth with PKCE and a separate browser binding cookie. Google remains available. Local provider tests, Ruff and partial frontend typecheck/build passed. Live OAuth and deployment pending. Before rollout verify both providers, cancelled consent, replay rejection and workspace history isolation.

## Workspace guidance
Added visible guide links, stage markers, expanded FAQ examples and sandbox error guidance. Tested public navigation locally at 360, 390 and 1280 px. Worker availability still needs live verification.
