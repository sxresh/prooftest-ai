# ProofTest AI Security Design (Proposed)

> **Status:** The six-member team approved the Milestone 4D authentication and session design recorded in `MVP_DECISIONS.md`. The Google OIDC provider adapter and OIDC transaction service are implemented. Authentication routes, user provisioning, session issuance, and application integration remain unimplemented. The requirements in `AGENTS.md` remain controlling.

## Security goals and boundaries

Treat user source, repository files, filenames, commit messages, test names, and model output as untrusted. Keep credentials server-side, authorize every protected operation at the backend, minimize retained data, and keep any future execution isolated. This design does not claim that a system is secure until implemented and reviewed.

## Authentication and authorization

- All user/analysis operations require an authenticated principal. The MVP has no project grouping. The frontend must not be trusted to enforce access control.
- For every request, the backend verifies authentication and checks resource ownership before returning or mutating data. The API proposal uses a non-disclosing `404` for unknown or inaccessible analysis resources.
- **Approved OIDC flow:** Google Authorization Code Flow with PKCE S256, state, and nonce. Validate issuer, audience, signature, expiry, nonce, and callback state. Map identities by issuer plus subject; never merge accounts by email. Do not implement custom password storage or expose provider tokens to browser JavaScript.
- **Approved session:** generate a 32-byte cryptographically random opaque session token and persist only its SHA-256 hash. Set a Secure, HttpOnly, SameSite=Lax, host-only cookie with Path `/`. Enforce a 30-minute idle timeout and 12-hour absolute lifetime. POST logout revokes the session. Prefer a same-origin browser/API deployment.
- **Approved CSRF design:** derive the session-bound token using HMAC and store only its hash in the existing session row. Support current and previous CSRF keys during an overlap period. On a concurrent rotation/update conflict, fail closed; do not accept an unverified token. The authenticated `GET /auth/csrf` endpoint returns the token without creating or extending the session, and must send `Cache-Control: no-store, private`, `Pragma: no-cache`, and `Vary: Cookie`. Restrict it and unsafe browser requests to the configured frontend origin; SameSite and strict CORS are additional controls.
- **Approved OIDC transactions:** persist short-lived state/nonce/browser-binding hashes and an encrypted PKCE verifier in the additive `oidc_login_transactions` table. Use a separate browser-binding cookie for each transaction, with 10-minute expiry and no per-browser transaction-count limit. Consume each transaction atomically once. Never store raw state, nonce, binding token, PKCE verifier, or provider tokens.
- **Approved logout:** `POST /auth/logout` requires CSRF validation, revokes the current session, and clears its cookie. Expired/revoked session cleanup is an operational task; it must not determine authorization, which checks expiry and revocation on every request.
- Keep GitHub access separate from application identity. Request only repository permissions needed for an explicitly selected workflow; keep access tokens server-side, redact them from logs, and support revocation.
- Gemini credentials remain server-side. Apply least privilege, timeouts, input/output limits, rate/usage limits, and safe provider error handling.
- Protect browser sessions with HTTPS and appropriate secure cookie/CSRF controls if cookie authentication is chosen. CORS must allow only approved origins.

**Still unresolved:** GitHub authorization mechanism and scopes; concrete provider credentials and deployment configuration; CSRF key storage/operational rotation schedule; and cleanup job cadence. These are implementation/operations details and do not change the approved authentication design. Account identity is issuer plus subject; no email-based linking is permitted.

## Secure code analysis

- Parse Python with `ast`; never import, evaluate, or execute submitted modules. Do not use `eval`, `exec`, dynamic imports, or package installation to inspect source.
- Run Ruff against controlled input without invoking arbitrary repository hooks or commands. Treat paths, encodings, file counts, source sizes, and parser errors as untrusted; impose the approved 320 KiB request-body, 256 KiB source, and 10,000-line limits before processing.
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

## Decisions and implementation prerequisites

The Google OIDC provider adapter (metadata discovery, authorization-code exchange, and ID-token validation) and OIDC transaction service are implemented. Authentication routes, user provisioning, session issuance, and application integration remain unimplemented; session and CSRF primitives are not yet wired into those routes. The approved identity, session, CSRF, and transaction decisions remain in force. GitHub permission flow before GitHub input is enabled; AWS secret store/workload identity; operational rate-limit implementation; backup deletion timing; logging/monitoring; and incident response remain unresolved. Docker execution remains outside the approved MVP and requires a separate future scope decision.
