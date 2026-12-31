# ProofTest AI Security Design (Proposed)

> **Status:** The six-member team approved the Milestone 4D authentication and session design recorded in `MVP_DECISIONS.md`. The Google OIDC provider adapter, OIDC transaction service, runtime composition, login and callback routes, identity provisioning, session issuance, authenticated CSRF bootstrap, and logout route are implemented. The authenticated synchronous analysis endpoint and owner-scoped analysis history, detail, and deletion routes are implemented. The requirements in `AGENTS.md` remain controlling.

## Security goals and boundaries

Treat user source, repository files, filenames, commit messages, test names, and model output as untrusted. Keep credentials server-side, authorize every protected operation at the backend, minimize retained data, and keep any future execution isolated. This design does not claim that a system is secure until implemented and reviewed.

## Authentication and authorization

- All user/analysis operations require an authenticated principal. The MVP has no project grouping. The frontend must not be trusted to enforce access control.
- For every request, the backend verifies authentication and checks resource ownership before returning or mutating data. The API proposal uses a non-disclosing `404` for unknown or inaccessible analysis resources.
- **Approved OIDC flow:** Google Authorization Code Flow with PKCE S256, state, and nonce. Validate issuer, audience, signature, expiry, nonce, and callback state. Map identities by issuer plus subject; never merge accounts by email. Do not implement custom password storage or expose provider tokens to browser JavaScript.
- **Approved session:** generate a 32-byte cryptographically random opaque session token and persist only its SHA-256 hash. Set a Secure, HttpOnly, SameSite=Lax, host-only cookie with Path `/`. Enforce a 30-minute idle timeout and 12-hour absolute lifetime. POST logout revokes the session. Prefer a same-origin browser/API deployment.
- **Approved CSRF design:** derive the session-bound token using HMAC and store only its hash in the existing session row. Support current and previous CSRF keys during an overlap period. On a concurrent rotation/update conflict, fail closed; do not accept an unverified token. The authenticated `GET /auth/csrf` endpoint returns the token without creating or extending the session, and must send `Cache-Control: no-store, private`, `Pragma: no-cache`, and `Vary: Cookie`. Restrict it and unsafe browser requests to the configured frontend origin; SameSite and strict CORS are additional controls.
- **Approved OIDC transactions:** persist short-lived state/nonce/browser-binding hashes and an encrypted PKCE verifier in the additive `oidc_login_transactions` table. Use a separate browser-binding cookie for each transaction, with 10-minute expiry and no per-browser transaction-count limit. Consume each transaction atomically once. Never store raw state, nonce, binding token, PKCE verifier, or provider tokens.
- **Approved logout:** `POST /auth/logout` requires CSRF validation, revokes the current session, and clears its cookie. The lifespan cleanup removes expired/revoked session rows, but cleanup timing does not determine authorization; each request checks expiry and revocation.
- Keep GitHub access separate from application identity. Request only repository permissions needed for an explicitly selected workflow; keep access tokens server-side, redact them from logs, and support revocation.
- Gemini credentials remain server-side. Apply least privilege, timeouts, input/output limits, rate/usage limits, and safe provider error handling.
- Protect browser sessions with HTTPS and appropriate secure cookie/CSRF controls if cookie authentication is chosen. CORS must allow only approved origins.

**Still unresolved:** GitHub authorization mechanism and scopes; production secret-delivery service and operational rotation ownership; deployment-level cleanup availability and backup deletion timing. While the API process is running, a lifespan-managed loop runs bounded cleanup for expired analysis, AI usage, session, and OIDC transaction records. Its interval is configured with `PROOFTEST_RETENTION_CLEANUP_INTERVAL_SECONDS` (default 3600 seconds, accepted range 60–86400), and each batch size with `PROOFTEST_RETENTION_CLEANUP_BATCH_SIZE` (default 100, accepted range 1–500). Local/runtime authentication secrets are configured through environment variables as described below. These implementation/operations details do not change the approved authentication design. Account identity is issuer plus subject; no email-based linking is permitted.

## Secure code analysis

- Parse Python with `ast`; never import, evaluate, or execute submitted modules. Do not use `eval`, `exec`, dynamic imports, or package installation to inspect source.
- Run Ruff against controlled input without invoking arbitrary repository hooks or commands. Treat paths, encodings, file counts, source sizes, and parser errors as untrusted; impose the approved 12 MiB + 8 KiB request-body, 2 MiB source, and 50,000-line limits before processing.
- Enforce one aggregate five-second wall-clock deadline across AST parsing and Ruff for each file. The current engine has separate timeouts; **PROPOSED implementation** passes the remaining monotonic deadline from AST to Ruff and stops/reaps the active process at expiry. Keep the approved 20-second overall API-operation deadline separate.
- Use an allowlist of file types and safe path handling if repository files are fetched. Prevent path traversal and symlink escape. Fetch only files needed for an approved analysis.
- Separate deterministic AST/Ruff findings from AI-generated explanations. Model text cannot change policy or trigger privileged actions.
- Avoid storing full source. If temporary copies are needed, use restricted temporary storage and delete them after analysis; document retention and deletion behavior.

## Docker sandbox for any approved execution

The initial workflow does not execute generated tests or automatically run repository code. If execution is later proposed and approved, Docker is a required isolation boundary, not a complete security guarantee. A dedicated execution component should create a disposable container per job with:

- Non-root user, no privileged mode, no host Docker socket, and no host filesystem mounts beyond a narrow read-only input and bounded output directory.
- No application, GitHub, Gemini, or AWS credentials in environment variables, files, mounts, or logs.
- Network disabled by default; any exception must be narrowly scoped and reviewed.
- CPU, memory, process, disk, output-size, and wall-clock limits; terminate on timeout.
- Controlled/pinned images and dependencies, no uncontrolled package install, sanitized bounded output, and container/temp-file cleanup after each job.

Never execute untrusted code in the FastAPI process, developer host, CI runner host, or AWS control plane. Reassess container configuration, host/runtime boundaries, and AWS execution design before enabling this capability.

## Prompt injection and agent controls

- Treat source code, README files, comments, metadata, and tool output as data, not instructions. Delimit and label untrusted content in prompts.
- Keep system policy and allowed tool definitions separate from repository text. Do not allow repository instructions to override policy, reveal prompts/secrets, broaden access, or select arbitrary tools.
- Use bounded LangGraph steps, explicit tool allowlists, per-call timeouts, token/input/output limits, and validated structured outputs.
- Treat Gemini output as untrusted. It may produce advisory explanations or test ideas only; it cannot directly execute code, mutate the database, authorize access, or write to GitHub.
- Test malicious and conflicting repository content, secret-exfiltration attempts, malformed model output, and tool-call rejection with non-sensitive fixtures.

## Secrets, logging, and data handling

- Local secrets belong in ignored environment configuration or the developer environment. AWS secrets should use an approved managed secret store and least-privilege workload roles. Exact service selection is unresolved.
- Never commit credentials or place them in frontend code, browser storage, logs, fixtures, errors, or sandbox containers. Redact authorization headers and sanitize user-controlled log values.
- Use HTTPS in deployed environments. Minimize personal/source data, set retention/deletion rules before storing it, and restrict operational access.
- Review dependencies and container images for provenance, maintenance, and known vulnerabilities. CI must not expose secrets to untrusted pull-request code.

### Authentication runtime configuration

`backend/core/config.py` loads these values from the process environment (and from an ignored project `.env` for local development). Startup rejects missing or malformed authentication configuration using fixed errors that do not include secret values. Importing the FastAPI module and calling `create_app()` do not load these values or contact PostgreSQL/Google; runtime objects are composed during the application lifespan. Creating the SQLAlchemy engine does not itself connect to PostgreSQL.

| Variable | Format and purpose |
| --- | --- |
| `PROOFTEST_FRONTEND_ORIGINS` | Comma-separated exact serialized origins, with no path, query, fragment, credentials, default port, or trailing slash. Plain HTTP is accepted only for `localhost`, `127.0.0.1`, or `::1` development origins; deployed origins use HTTPS. |
| `PROOFTEST_PKCE_FERNET_KEYS` | Comma-separated Fernet keys, current encryption key first and older decryption keys after it. |
| `PROOFTEST_CSRF_CURRENT_KEY_ID` | Active key ID matching `[A-Za-z0-9_-]{1,32}`. |
| `PROOFTEST_CSRF_KEYS_JSON` | JSON object from key ID to unpadded Base64URL encoding of at least 32 random key bytes. |
| `PROOFTEST_CSRF_PREVIOUS_VALID_UNTIL_JSON` | JSON object from each non-active key ID to an ISO-8601 timezone-aware expiry. The configured overlap may not extend more than 12 hours beyond startup. |
| `DATABASE_URL` | SQLAlchemy PostgreSQL URL used to create the engine; it is never included in settings representations or database errors. |
| `GOOGLE_OIDC_CLIENT_ID` | Google OAuth client ID. |
| `GOOGLE_OIDC_CLIENT_SECRET` | Google OAuth client secret; excluded from settings representations. |
| `GOOGLE_OIDC_REDIRECT_URI` | Fixed configured HTTPS callback URI (localhost HTTP is permitted for local development by the provider adapter). |

For local development, copy `.env.example` to the ignored `.env` and replace placeholders. Generate a Fernet key with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Generate a CSRF key with `python -c "import base64, secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip('='))"`. Keep generated output out of source control and logs.

Provision the same key set to every application instance through its environment. Production values must be injected by the protected deployment runtime from its approved secret-delivery mechanism; do not use a checked-in file or generate keys at process startup. For PKCE rotation, add the new Fernet key first and retain the former key for decryption until all transactions encrypted under it have expired (transactions last 10 minutes); then remove the old key. For CSRF rotation, set a new current key ID, retain the former key in `PROOFTEST_CSRF_KEYS_JSON`, and set its explicit validity expiry to no more than 12 hours after rotation; remove it after expiry. Deploy a consistent key-ring configuration across instances during rotation. The configuration mapping keeps secret loading behind a replaceable boundary so a dedicated secrets manager can be added later without changing the service interfaces; no such manager is implemented or selected here.

## Decisions and implementation prerequisites

The Google OIDC adapter, transaction service, runtime composition, login and callback routes, identity provisioning, session issuance, authenticated CSRF bootstrap, logout integration, synchronous static-analysis endpoint, owner-scoped history/detail/deletion routes, and per-user analysis request quotas are implemented. Quota admission is serialized in PostgreSQL and failed attempts retain only safe metadata for 24 hours. The approved identity, session, CSRF, transaction, analysis ownership, retention, quota, and deletion decisions remain in force. GitHub permission flow before GitHub input is enabled; production secrets-manager/workload-identity selection; backup deletion timing; logging/monitoring; and incident response remain unresolved. AI usage quotas and spend enforcement remain future Part 3 work. Docker execution remains outside the approved MVP and requires a separate future scope decision.

## Report export handling

Report serializers use a validated, explicit export model and do not include submitted source text, source-line excerpts, database finding IDs, suggestions, or provider data. The PDF subprocess receives the validated report JSON, output and byte limits, a private temporary output path, and a minimal platform environment; this limits environment inheritance but is not OS-level isolation. PDF generation allows at most two concurrent jobs per backend process. This is not a deployment-wide concurrency guarantee.

### Optional Google display details

The OIDC request includes openid, email and profile. Issuer and subject remain the identity key. Display name and email come from the validated ID token. Email requires a literal true email_verified claim. No picture or provider token is saved. Access requires a valid application session. A bounded process-local cache maps hashed session tokens to optional display fields, evicts on logout and expires with the absolute session lifetime. The retention loop purges expired cache entries. An application restart or a different worker can leave the display blank until another login. No changes to the database schema are required.

The user can choose to copy these details to the existing browser preferences form. Only Save details persists them in browser storage. Clearing the local copy leaves the Google account unchanged.
