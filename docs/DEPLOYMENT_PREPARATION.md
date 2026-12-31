# ECS Fargate Deployment Preparation

## Container

The root `Dockerfile` builds the Python backend from `pyproject.toml` and `backend/` only. It uses Python 3.12 slim, installs runtime project dependencies in a build stage, runs as UID/GID 10001, and starts one Uvicorn worker on `0.0.0.0:8000`. SIGTERM is Uvicorn's normal shutdown signal; its graceful shutdown window is 30 seconds. ECS container `stopTimeout` should be at least 30 seconds and no more than the platform-supported maximum.

The command caps active Uvicorn connections at four per task. This is an initial task-level bound, not a per-analysis semaphore. The analysis route permits one active attempt per user, while different users may run concurrently. Load testing must confirm this limit and task size; return 503 backpressure is preferable to unbounded child-process creation.

## Initial sizing and database budget

Use **1 vCPU and 2 GiB memory per task** as a conservative starting point for staging, with one Uvicorn worker and at most four concurrent connections. The parent process may start an AST child and a Ruff child during an analysis; PDF export has a separate two-worker-per-process semaphore. These limits are per task/process. Fargate does not provide per-child-process memory isolation. Observe peak memory and latency under representative concurrent requests before production scaling; increase task size or lower concurrency if needed.

The SQLAlchemy engine currently uses its standard QueuePool defaults: pool size 5 and overflow up to 10 connections per task. Budget at most 15 application connections per replica, plus migration/administration connections, when setting the RDS connection ceiling. At a two-task initial service size, the theoretical application pool ceiling is 30. Any future pool-size change must be coordinated with the maximum ECS desired count.

## Health and migrations

- `GET /health` is liveness-only and does not contact PostgreSQL.
- `GET /ready` runs a read-only `SELECT 1` and returns only `ready` or `not_ready`; configure it as the ALB target health check if database-dependent requests must not be routed to an unready task.
- Alembic does not run from application startup. The image includes `alembic.ini` and the migration source; apply migrations once with `python -m alembic -c /app/alembic.ini upgrade head` in a controlled one-off task before rolling out application tasks. Do not run one migration command per replica.

## Frontend delivery

`npm run build` creates the Vite static bundle for S3 and CloudFront. `VITE_API_BASE_URL` is build-time configuration; an unset value gives relative API paths and supports same-origin CloudFront routing to the ALB. Vite is configured to expose only that variable prefix. Its value is browser-visible and must not contain a secret.

Configure CloudFront with a private S3 origin using Origin Access Control and an ALB origin for `/auth/*`, `/api/*`, `/health`, and `/ready`. Do not cache API/auth/health/ready responses. Forward all OAuth callback query parameters, `Origin`, `Cookie`, and `X-CSRF-Token` to the ALB; allow `OPTIONS` and preserve backend `Set-Cookie` responses. Route SPA document requests to `index.html` while keeping API/auth paths on the ALB origin. The deployment uploads hashed assets first and `index.html` last, then invalidates CloudFront. Enable S3 versioning or retain the previous release bundle so frontend rollback can restore a matching `index.html` and assets.

## ECS configuration prerequisites

Inject validated backend settings through the ECS task definition and Secrets Manager, including the PostgreSQL URL, Google OAuth client credentials, PKCE encryption keys, CSRF key ring, and exact HTTPS frontend origin. Configure the Google callback URI to the stable HTTPS API path. Private tasks need outbound HTTPS to Google's OIDC endpoints through the approved egress design. Production URL validation requires RDS TLS hostname and CA verification; the runtime image includes the public AWS RDS CA bundle at `/etc/ssl/certs/rds-global-bundle.pem`. Configure private security-group access, CloudWatch log retention/alarms, and a task stop timeout compatible with the 30-second Uvicorn graceful shutdown.

This repository preparation does not provision AWS resources or define a production GitHub Actions trust policy. Container scanning, CI checks, ECR publishing, deployment-role OIDC restrictions, backups, restore validation, and rollback remain deployment prerequisites.

## Runtime environment checklist

`Settings.from_environment()` reads process environment variables and optionally loads the repository-root `.env` for local development. The container image excludes `.env` files; ECS must inject settings explicitly. No secret value belongs in the image, frontend, shell history, or logs.

### Required for every backend start

| Variable | Requirement |
| --- | --- |
| `PROOFTEST_FRONTEND_ORIGINS` | Required comma-separated exact origins. No path, query, fragment, credentials, trailing slash, or explicit default port. HTTP is allowed only for `localhost`, `127.0.0.1`, or `::1` outside production; `prod`/`production` requires HTTPS. Duplicate origins are rejected. |
| `PROOFTEST_PKCE_FERNET_KEYS` | Required comma-separated Fernet keys. Every key must be a valid URL-safe Fernet key; duplicate keys are rejected. The first key encrypts new PKCE verifiers; later keys are decryption-only rotation keys. |
| `PROOFTEST_CSRF_CURRENT_KEY_ID` | Required key ID matching `[A-Za-z0-9_-]{1,32}` and present in the key map. |
| `PROOFTEST_CSRF_KEYS_JSON` | Required JSON object mapping each key ID to canonical unpadded Base64URL key bytes. Every key must decode to at least 32 bytes. The current ID must be present. |
| `DATABASE_URL` | Required SQLAlchemy URL using `postgresql+psycopg`, `sqlite`, or `sqlite+pysqlite`, with a database name. Production accepts PostgreSQL only, requires a host, and rejects URLs without `sslmode=verify-full` plus `sslrootcert=/etc/ssl/certs/rds-global-bundle.pem`. The backend image downloads the public AWS RDS global CA bundle from the official AWS truststore endpoint during image build. |
| `GOOGLE_OIDC_CLIENT_ID` | Required non-empty Google OAuth client ID. |
| `GOOGLE_OIDC_CLIENT_SECRET` | Required non-empty Google OAuth client secret. Keep server-side. |
| `GOOGLE_OIDC_REDIRECT_URI` | Required URI with a host, no embedded credentials or fragment. HTTPS is required except HTTP on `localhost` or `127.0.0.1` for local development. Configure the exact production callback in Google OAuth. |

`PROOFTEST_CSRF_PREVIOUS_VALID_UNTIL_JSON` is optional and defaults to `{}`. When previous CSRF keys exist, it must be a JSON object with exactly one timezone-aware ISO-8601 expiry per non-current key; no expiry may be more than 12 hours in the future. A previous key remains accepted only through its expiry.

`PROOFTEST_ENVIRONMENT` defaults to `development`; set it to `production` in ECS to activate HTTPS-origin and PostgreSQL-only validation. Other optional settings are `PROOFTEST_APP_NAME` (default `ProofTest AI API`), `PROOFTEST_HOST` (default `127.0.0.1`), `PROOFTEST_PORT` (default `8000`, integer 1–65535), `PROOFTEST_RETENTION_CLEANUP_INTERVAL_SECONDS` (default 3600, integer 60–86400), and `PROOFTEST_RETENTION_CLEANUP_BATCH_SIZE` (default 100, integer 1–500). The container command explicitly binds Uvicorn to `0.0.0.0:8000`.

### Safe local container smoke start

This disposable configuration only checks container startup and `/health` plus `/ready`. It uses a local SQLite file in the container and dummy OIDC strings that pass non-empty validation; Google sign-in will not work, and no production credential is used. It does not create the application schema or test authenticated requests.

In PowerShell, from the repository root, generate ephemeral local keys directly into the current process environment. The generated values are captured by assignments and are not printed:

```powershell
$env:PROOFTEST_ENVIRONMENT = "development"
$env:PROOFTEST_FRONTEND_ORIGINS = "http://localhost:5173"
$env:PROOFTEST_PKCE_FERNET_KEYS = (& .\.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode('ascii'))").Trim()
$env:PROOFTEST_CSRF_CURRENT_KEY_ID = "local"
$env:PROOFTEST_CSRF_KEYS_JSON = (& .\.venv\Scripts\python.exe -c "import base64,json,secrets; print(json.dumps({'local':base64.urlsafe_b64encode(secrets.token_bytes(32)).decode('ascii').rstrip('=')}))").Trim()
$env:PROOFTEST_CSRF_PREVIOUS_VALID_UNTIL_JSON = "{}"
$env:DATABASE_URL = "sqlite+pysqlite:////tmp/prooftest-local.db"
$env:GOOGLE_OIDC_CLIENT_ID = "local-only-client"
$env:GOOGLE_OIDC_CLIENT_SECRET = "local-only-placeholder"
$env:GOOGLE_OIDC_REDIRECT_URI = "http://localhost:8000/auth/callback"
docker build -t prooftest-ai:local .
docker run --rm --name prooftest-local -p 127.0.0.1:8000:8000 --env PROOFTEST_ENVIRONMENT --env PROOFTEST_FRONTEND_ORIGINS --env PROOFTEST_PKCE_FERNET_KEYS --env PROOFTEST_CSRF_CURRENT_KEY_ID --env PROOFTEST_CSRF_KEYS_JSON --env PROOFTEST_CSRF_PREVIOUS_VALID_UNTIL_JSON --env DATABASE_URL --env GOOGLE_OIDC_CLIENT_ID --env GOOGLE_OIDC_CLIENT_SECRET --env GOOGLE_OIDC_REDIRECT_URI prooftest-ai:local
```

In a second PowerShell window, check the two endpoints:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/ready
```

Stop the foreground container with Ctrl+C. Remove the temporary key variables from the first shell without printing them:

```powershell
Remove-Item Env:PROOFTEST_PKCE_FERNET_KEYS, Env:PROOFTEST_CSRF_KEYS_JSON
```

For authenticated local testing, use a disposable, migrated PostgreSQL database and actual local Google OAuth test credentials delivered through process environment variables. Do not use the SQLite smoke setup for authenticated tests.

### Production secret handling

Generate each PKCE Fernet key with Python's `cryptography` Fernet generator on a trusted workstation or controlled secret-generation process. Capture generator output directly into the approved secret-delivery path; do not print it, paste it into source control, put it in command-line arguments, or save it in a repository file. Store the complete comma-separated key ring in Secrets Manager. Keep the current encryption key first and retain prior keys only for decrypting still-live transactions (the verifier TTL is 10 minutes); remove an old key after that overlap has safely elapsed. Generate CSRF HMAC key bytes independently with a cryptographic random generator and provide them in the validated CSRF JSON format. Every ECS replica must receive the same key-ring versions during a rollout.

## GitHub Actions preparation

`.github/workflows/ci.yml` runs backend tests, Ruff lint/format checks, frontend tests/typecheck/build, and a non-publishing Docker build for pull requests to `main` and pushes to `main`. Its only GitHub permission is `contents: read`; it does not request AWS OIDC or read production secrets. Python and npm package caches are keyed by `pyproject.toml` and `frontend/package-lock.json` respectively. Actions are pinned to reviewed full commit SHAs and should be updated through reviewed changes.

The backend CI job starts an ephemeral PostgreSQL 16 container bound to loopback port 5433, applies migrations to its dedicated `prooftest_test` database, and exposes `PROOFTEST_TEST_DATABASE_URL` only to that job. The application `DATABASE_URL` used during tests points to in-memory SQLite, and the PostgreSQL fixtures independently verify host, port, database, user, and migration revision. The local Windows runner cannot execute Docker; PostgreSQL tests remain to be confirmed by GitHub Actions.

The local Windows run returned HTTP 503 for the four PDF export cases. Direct PDF generation succeeds, while the supervised worker encounters `PermissionError: [Errno 13] Permission denied` opening its output file under the runner's user Temp directory. This environment restriction does not justify changing production temporary-file handling; confirm PDF tests on the Linux GitHub runner. Ruff formatting was applied only to the four reported files, and Ruff lint plus format checks pass for those files.

### Phase 2 deployment templates

`.github/workflows/deploy-ecs.yml` and `.github/workflows/migrate-ecs.yml` are manual, fail-closed templates. The deploy job uses the `production-deploy` GitHub Environment; the migration job uses `production-migration`. Both Environments restrict deployments to the `main` branch. Required reviewer protection is unavailable in the current GitHub configuration, so these Environments do not provide a required human approval gate. Each workflow also requires `main`, a separate explicit workflow input, and its matching opt-in repository variable (`AWS_DEPLOY_ENABLED` or `AWS_MIGRATION_ENABLED`) set exactly to `true`. Migration requires a separate false-by-default `backup_verified` confirmation. Deployment additionally requires confirmation that the migration workflow succeeded for the same commit. Keep both opt-in variables unset or false until the production roles and resources have been reviewed.

The repository-side ECS definition is `deploy/ecs-task-definition.json`. `scripts/render_ecs_task_definition.py` fills it from GitHub Environment variables before AWS credentials are requested; it does not read secret values. The template fixes Fargate `awsvpc`, 1 vCPU/2 GiB, the non-root UID, one port 8000 container, a liveness check at `/health`, a 60-second stop timeout, and CloudWatch logging. The ALB target group should use `/ready` on port 8000 for database readiness. Use target type `ip` for Fargate tasks.

Keep both enablement flags at repository scope only. GitHub evaluates the job condition before environment variables are available. The deployment gate checks the latest manual migration run for the same SHA on main, then checks the exact attempt for the completed migration job and successful ECS exit-code step. A skipped, missing, failed or pending result blocks deployment even if an older run passed. Investigate before retrying to avoid repeating an applied migration.

Configure these non-secret variables in the matching GitHub Environment after the resources exist. Keep deployment variables in `production-deploy` and migration-only variables in `production-migration`:

- Deployment identity and target: `AWS_ACCOUNT_ID`, `AWS_DEPLOY_ROLE_ARN`, `AWS_MIGRATION_ROLE_ARN`, `AWS_ECR_REPOSITORY`, `AWS_ECS_CLUSTER`, `AWS_ECS_SERVICE`, `AWS_ECS_TASK_DEFINITION` (family), `AWS_ECS_CONTAINER_NAME`, `AWS_ECS_EXECUTION_ROLE_ARN`, `AWS_MIGRATION_EXECUTION_ROLE_ARN`, and `AWS_CLOUDWATCH_LOG_GROUP`.
- Frontend target/build: `AWS_S3_FRONTEND_BUCKET`, `AWS_CLOUDFRONT_DISTRIBUTION_ID`, and optional `VITE_API_BASE_URL` (leave unset for same-origin relative API routes).
- API deployment only, public runtime config: `PROOFTEST_FRONTEND_ORIGINS`, `GOOGLE_OIDC_CLIENT_ID`, `GOOGLE_OIDC_REDIRECT_URI`, and `PROOFTEST_CSRF_CURRENT_KEY_ID`. `PROOFTEST_CSRF_PREVIOUS_VALID_UNTIL_JSON` is optional and defaults to `{}`.
- API deployment only, secret references (ARNs only): `AWS_SECRET_DATABASE_URL_ARN`, `AWS_SECRET_GOOGLE_OIDC_CLIENT_SECRET_ARN`, `AWS_SECRET_PKCE_FERNET_KEYS_ARN`, and `AWS_SECRET_CSRF_KEYS_JSON_ARN`. These reference four Secrets Manager values; no credential value is stored in GitHub Actions or the repository.
- Migration only: `AWS_MIGRATION_ECR_REPOSITORY`, `AWS_SECRET_MIGRATION_DATABASE_URL_ARN`, the migration log group in `AWS_CLOUDWATCH_LOG_GROUP`, `AWS_MIGRATION_ROLE_ARN`, `AWS_ECS_SUBNETS`, and `AWS_ECS_SECURITY_GROUPS` (comma-separated private subnet and security group IDs).

The deploy workflow builds and publishes a run-unique image tag containing the commit SHA, registers the rendered task definition, updates the existing service, and waits for ECS stability. It fails closed unless successful CI and migration workflow runs exist for the exact commit. A failed ECS rollout is reported; the workflow does not automatically roll back. Restore the previous ECS task-definition revision manually after checking service health. The migration workflow builds a separate migration-tagged image for its run, renders a task definition without Google client credentials, registers it, then starts a one-off Fargate task with public IP assignment disabled and command `python -m alembic -c /app/alembic.ini upgrade head`. The `prooftest-ai-migration` family supplies only the dedicated migration database URL and the production environment flag. Its command is embedded in the rendered definition. Use a schema-scoped database login distinct from the API and RDS master logins, with verified TLS. It checks the stopped task's container exit code and never changes the service. Workflow concurrency serializes migration runs, but operators must still dispatch only once per intended schema revision; database migrations are not automatically rolled back. Take and verify a database backup before the migration; review migration reversibility/forward-recovery and rollback compatibility first.

The GitHub OIDC trust policies require audience `sts.amazonaws.com` and distinct exact subjects: deploy `repo:sxresh/prooftest-ai:environment:production-deploy`; migration `repo:sxresh/prooftest-ai:environment:production-migration`. These subjects must match the workflow Environment names exactly. Both GitHub Environments restrict deployments to `main`; required reviewer protection is unavailable in the current GitHub configuration. Use distinct deployment and migration roles. Both GitHub roles need `ecr:GetAuthorizationToken` on `*`, plus `BatchCheckLayerAvailability`, `InitiateLayerUpload`, `UploadLayerPart`, `CompleteLayerUpload`, and `PutImage` scoped to each role’s own ECR repository. The deployment role additionally needs `ecs:RegisterTaskDefinition`, `ecs:UpdateService`, and `ecs:DescribeServices`; `s3:ListBucket` on the frontend bucket; `s3:PutObject` on its objects; `cloudfront:CreateInvalidation` on the distribution; and `iam:PassRole` only for `AWS_ECS_EXECUTION_ROLE_ARN` with `iam:PassedToService=ecs-tasks.amazonaws.com`. Its GitHub token also needs only `actions:read` to verify successful same-commit CI and migration runs. The migration role needs `ecs:RegisterTaskDefinition`, `ecs:RunTask`, and `ecs:DescribeTasks` constrained to the intended task definition and cluster, plus `iam:PassRole` only for `AWS_MIGRATION_EXECUTION_ROLE_ARN`; it must not update the service. The task execution roles need `ecr:GetAuthorizationToken` on `*`, `ecr:BatchGetImage`, `ecr:GetDownloadUrlForLayer`, and `ecr:BatchCheckLayerAvailability` on the corresponding repository, CloudWatch Logs stream-write actions on the configured log group, and `secretsmanager:GetSecretValue` scoped to their references. The production execution role can read four secret ARNs; the migration execution role can read only the migration database secret. Include `kms:Decrypt` only if a customer-managed key protects those secrets. The application task role can be omitted until the application needs AWS API access. CI remains `contents: read` only and has no AWS permissions.

### Network, DNS, and release requirements

Place ECS tasks and RDS in private subnets with no public IP. Permit ALB ingress on HTTPS only from CloudFront origin-facing addresses where security-group quotas allow; permit ALB-to-task ingress only on port 8000 from the ALB security group. Permit task-to-RDS ingress only on the selected PostgreSQL port from the ECS task security group; do not expose RDS publicly. For private task startup without NAT, add interface endpoints with private DNS for ECR API, ECR Docker, CloudWatch Logs, and Secrets Manager, and an S3 gateway endpoint for ECR image layers. Permit endpoint HTTPS ingress from the ECS task security group and restrict endpoint policies to needed resources. Those endpoints do not provide outbound access to Google's OIDC endpoints. The backend must make HTTPS requests to Google for OIDC discovery, JWKS, and token exchange, so a secure outbound path (NAT or an explicitly approved egress proxy) is a launch blocker; do not assign public IPs to tasks as a workaround.

CloudFront should use an S3 private origin with Origin Access Control and route `/auth/*`, `/api/*`, `/health`, and `/ready` to the ALB without caching those responses. Forward OAuth callback query parameters and session cookies. Use `/ready` for ALB target health checks. The S3 bucket should block public access. A workable hostname plan is `app.prooftest.in` for the viewer and a separate origin hostname such as `origin.prooftest.in` for CloudFront-to-ALB HTTPS; both require matching DNS and certificates. Configure the viewer certificate in `us-east-1` and the ALB origin certificate in `ap-south-1`. Since DNS is managed at GoDaddy, add ACM validation CNAME records and the CloudFront/origin CNAME records there. Decide how the apex `prooftest.in` should behave (for example, an approved redirect) before launch; do not assume a GoDaddy apex CNAME is supported. Configure the Google OAuth authorized origin to the exact HTTPS viewer origin and callback to its exact public HTTPS `/auth/callback` URL.

The initial one-task, Single-AZ RDS design is lower cost but has no task or database availability redundancy. Decide whether that availability level is acceptable for the first production users. Enable RDS encryption, automated backups/PITR and a defined retention period; rehearse restore before launch. Configure CloudWatch log retention and alarms for task exits, ALB 5xx/target health, RDS health/storage/connections, and deployment failure. Keep ECR tags immutable and define image retention. A rollback must redeploy a prior image/task definition; database changes need a compatible forward-fix or an approved restore plan.

No AWS account, resources, GitHub Environment values, secret ARNs, or deployed OIDC trust are included in the repository. Both workflow gates remain disabled by default. Do not enable them until the network egress choice, DNS hostnames, database availability/backup policy, IAM scopes, available Environment protections, and migration/rollback procedure are reviewed. Required reviewer protection is currently unavailable.
