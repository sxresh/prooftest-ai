# Assumptions

- Analysis timestamps use the database clock. When an old completion predates creation, display and export creation time as a lower bound. The original finish time remains stored and exact duration cannot be recovered.
- Session activity is measured at successful response creation for authenticated analysis and report routes. If renewal storage fails after a completed operation, preserve the response and log a generic warning.
- The repository is an active project, not an empty scaffold; existing implementation and user changes must be preserved.
- Stack and commands were taken from the existing Python project manifest, Vite package scripts, frontend README, and prior verified project reports.
- The backend development command `python -m uvicorn backend.api.app:app --host localhost --port 8000` is a candidate inferred from the app entry point and Uvicorn dependency; it has not been validated here as the current local startup procedure.
- PostgreSQL test fixtures read `PROOFTEST_TEST_DATABASE_URL`, reject the configured application database, and require pre-migrated schema. They do not themselves enforce the exact `localhost:5433/prooftest_test` target. The interactive runner enforces that target before pytest; the user reports it succeeded on Windows. The assistant execution environment could not provide input to `getpass`.
- A local Google OAuth flow requires valid authorized localhost configuration; no credentials or `.env` contents were inspected.
- Test counts, database revision/table state, and the successful cleanup-test and PostgreSQL integration-suite runs recorded in `docs/PROGRESS.md` are user-reported results, not independently rerun during this documentation update.
- The cleanup test's `finally` clause is scoped to its generated usage-record UUIDs; historical orphan rows from earlier runs are not assumed to have been removed.
- Product scope beyond existing implementation remains a proposal pending approval by all six team members.
- Phase 2 repository templates assume GitHub `main` is the protected production branch and that a protected GitHub Environment named `production` will require approval; neither GitHub setting is created or verified by repository changes.
- Phase 2 ECS task rendering accepts secret ARNs and public configuration only. Runtime database/OAuth/PKCE/CSRF values are expected to live in Secrets Manager and are never loaded by the renderer.
- Private ECS tasks cannot reach Google's OIDC endpoints through AWS service VPC endpoints alone. NAT or a separately approved controlled egress proxy is required; no public task IP is an acceptable substitute.
- `app.prooftest.in` and `origin.prooftest.in` are candidate hostnames for architecture documentation, not confirmed DNS records. The GoDaddy apex-domain redirect method remains undecided.
- The requested initial single-task and Single-AZ design is treated as a cost choice with accepted availability risk pending owner confirmation.

## Seven-language local workspace

The requested language expansion supersedes the Python-only file restriction for individual UTF-8 source files. JavaScript, TypeScript and Go supplement Python, Java, C and C++. Tree-sitter syntax and selected structural checks run in the bounded worker. There is no compilation, execution, dependency resolution or type checking. Ruff remains Python-only.

Source stays in React memory for review and is sent to the local API on submission and recheck. Each recheck creates a saved report. History has no source editor unless the user supplies the source again. Rule-based edits may change semantics. On-device AI requires a compatible browser, model availability and explicit opt-in. The browser may download model weights. Suggestions are never applied to the original file.

### No-cost demo hosting candidate

Use one [Render Free web service](https://render.com/docs/free) for FastAPI and built Vite assets on the existing [custom domain](https://render.com/docs/custom-domains), with [Neon Free PostgreSQL](https://neon.com/pricing). Expect cold starts after 15 minutes idle and monthly usage limits. Budget separately for the existing domain renewal. No guarantee of production uptime.

Before deploying, build the frontend in a container stage, serve its assets and SPA fallback outside API and auth routes, bind to the assigned PORT, and support the provider CA with verify-full TLS without weakening RDS verification. Configure the canonical HTTPS origin, secure cookies, trusted proxy, Google OAuth callback, secret storage and a separate migration role. Verify database connectivity and quotas, test redirects, account isolation, logout and downloads, and schedule retention cleanup. No cloud, DNS or OAuth changes were made.

## Project review workspace
ZIP browsing is client-side and file-by-file. No project-wide dependency analysis or execution. Selected paths appear in saved reports. The archive and edits live only in the active review workspace. Limits are 8 MiB compressed and selected-source total, 256 entries, 50 supported non-empty files and 2 MiB per file. Hidden, vendor and common build directories are skipped.
Requirements are ephemeral. Include/exclude match raw case-sensitive text including comments. Other lines use keyword evidence. Sending requirements to Gemini requires separate explicit permission. Cloud conclusions are advisory.
Test plans use local heuristics and user-supplied input => expected examples. Boundary values are candidates. Downloads include requirement text and edits. Execution is a proposal only.
Only explicitly authorized trusted Python drafts may run in local Docker Desktop. Static analysis remains non-executing. Production execution remains disabled. See EXECUTION_PROPOSAL.md for limitations.

## Opt-in Python repair
The local browser coordinates up to three Gemini requests per run, with one saved analysis per request. A separate per-run confirmation covers sharing draft, selected findings, stdin, expected stdout and case statuses and running generated drafts in the local sandbox. Actual stdout is excluded from the repair evidence. Use non-sensitive, trusted examples only. Each proposal must strictly increase the set of passing cases. The loop stops on a regression, unchanged score, repeated source, blocked code, incomplete check, provider error or full pass. Stopping prevents further rounds but does not cancel an in-flight request. Best source is held in memory, never restored from history. Download before leaving. Automated drafts have extra Docker-side AST restrictions including no imports. This filter is not a security boundary. Public execution remains disabled.

Local sandbox scope includes Java, C, C++, Go, JavaScript and TypeScript under the existing development-only Python opt-in. Docker shares a kernel. Public execution remains blocked pending independent isolation and review. See EXECUTION_PROPOSAL.md.

The separate SSH worker assumes a dedicated Linux guest host and enforced Kata runtime. Desktop tests exercise local Docker only. See SANDBOX_WORKER.md for release gates.

Modal is an optional, disabled worker provider. Personal free credits, VM runtime availability and compatibility with the inner Docker restrictions require live validation before any rollout.
Modal batching is opt-in. One admission counts every case and permits at most three simultaneous independent VMs. Local browser acceptance uses test identities and synthetic source only.

## Neon PostgreSQL

Use the Neon Connect pooled postgresql:// URL as DATABASE_URL for the application.
Keep the migration role separate. Give Alembic the direct URL as DATABASE_URL in its own process,
or set MIGRATION_DATABASE_URL alongside the matching runtime URL in a migration-only process.
Never give the web service owner credentials. Use standard ep-*.neon.tech hosts on 5432,
a simple database name, and URL-encoded credentials. Only sslmode=require or verify-full,
sslrootcert=system and channel_binding=require are accepted as optional dashboard parameters.
The driver always uses verify-full with certifi public roots and required channel binding.
Each process allows two idle connections plus three overflow connections, with ten-second
checkout and connection timeouts. Budget for all workers. Automatic preparation is disabled
on pooled endpoints. Keep all advisory locks transaction scoped.

For a read-only preflight put DATABASE_URL and MIGRATION_DATABASE_URL on separate lines
in ~/.prooftest-neon.env outside Git, restricted to your account. Run python -m scripts.check_neon
from the repo root. Exit 0 means both TLS connections see the expected public Alembic revision,
2 means absent or mismatched revision, 1 indicates a configuration or query failure.
The check may wake a sleeping compute. It does not validate write grants or apply migrations.
Use a disposable test branch for future write tests. Never point integration tests at production.

## Live test boundaries

The temporary Neon test database shared a branch and compute with the main database.
The data is retained separately. Do not assume branch-level isolation.
Synthetic three-case checks are examples, not a guarantee of arbitrary program correctness.
Verification downloads are tab-local. History exports cover saved static findings.

## Worker admission and deployment boundary

Run a single API worker per instance. Each process admits one running job and one
in-memory waiter for up to 40 seconds. The worker host lock and quota ledger are
authoritative across instances. Multiple worker hosts would need shared admission
accounting before scaling out. Use a 50 second or greater upstream review timeout
with transport margin, and provision a separate longer deadline for code tests.
The API container disables raw access logs to avoid logging OAuth callback URLs.
Require sanitized observability at ingress. Verify paid-provider limits independently.

The Docker Desktop burst exercise substitutes local transport and Docker Desktop
for production SSH and Kata. Busy counts are client admission outcomes, not HTTP
measurements. No live provider stress or public capacity claim is implied.

Queue defaults assume one Uvicorn process and one persistent worker ledger.
A 24-account wait list and rolling 40/account and 200/global Modal case limits
are initial engineering choices. No provider price or available balance is assumed.
Cancellation stops waiting and further repair rounds. Already dispatched work can finish.

The user selected the GoDaddy apex prooftest.in. Public DNS must resolve and
ownership must be verified before registering production OAuth redirects.
Render Free is a preview option only. Keep the primary Dockerfile unchanged.

The full hosting template assumes a separately provisioned and reachable
SSH worker. Free Render acceptance testing does not include that host or
provider charges. Keep full and static configurations separate. Production
identity keys must be provisioned independently of source control.

## 2027-01-01 · Check workflow

Test mode prepares cases only. Existing sandbox authorization and availability still apply. Free text is guidance, not executable proof. Guest mode uses illustrative public examples. Google remains the configured sign-in provider.


## Optional GitHub login
Register a dedicated GitHub OAuth App with callback https://prooftest.in/auth/github/callback. Route /auth/* to the API. Set PROOFTEST_GITHUB_CLIENT_ID, PROOFTEST_GITHUB_CLIENT_SECRET (server secret manager only) and PROOFTEST_GITHUB_CALLBACK_URL to the matching configuration on every API instance. Restart and verify /auth/providers. Remove the secret and restart to disable. Only read:user is requested. GitHub numeric IDs are separate from Google identities. No automatic linking or repository access. Review privacy copy before activation.

## Test evidence
Worker failures remain unverified. Log only exit codes and fixed failure categories, never input, output or SSH stderr. No automatic fallback execution.
