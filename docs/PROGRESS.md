# Progress

## Done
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

## In progress
- Phase 2 CI/CD preparation: added a no-AWS-permissions CI workflow and a manually gated GitHub OIDC ECR/ECS deployment template. Deployment is disabled until the `AWS_DEPLOY_ENABLED` repository variable and production environment/resource configuration are explicitly set. Local frontend tests passed (141); backend regression had 532 passed, 13 skipped, and 4 PDF report failures returning 503. Ruff lint passed; repo-wide format check found four pre-existing files needing formatting. No local GitHub workflow syntax checker is installed.
- ECS Fargate preparation: a non-root backend Dockerfile and minimal `.dockerignore` were added; `/ready` checks PostgreSQL separately from `/health`. Deployment sizing and CloudFront routing notes are in `docs/DEPLOYMENT_PREPARATION.md`. Docker CLI is unavailable in the current environment, so the container image build remains unverified.
- Bounded repository cleanup for expired terminal analyses, AI usage ledger rows, expired/revoked sessions, and expired/consumed OIDC transactions is implemented and invoked by a FastAPI lifespan-managed background loop. The loop runs at a validated configurable interval (default one hour), uses a validated configurable batch size (default 100, maximum 500), bounds each operation to five batches per cycle, isolates failures, and waits for in-flight work before engine disposal. Migration `20261221_0003` adds session retention indexes and is verified on the local test database. Backup-retention behavior remains pending.
- Production secret delivery, deployment architecture, monitoring, rollback, and incident-response ownership remain pending. The project is not production-ready.

## Next
- Confirm the intended persistent development database connection before repeating Google sign-in.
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
