# Authentication Runtime Configuration — Completion Record

**Status:** Implementation and local verification complete; ready for team review. This record does not imply team acceptance.

## Scope delivered

- Added validated environment configuration for exact frontend Origins, persistent PKCE Fernet key rings, and CSRF HMAC key rings with an active key ID and explicit previous-key expiry.
- Added environment parsing through a mapping boundary so another configuration provider can be introduced later without changing the authentication services.
- Added FastAPI lifespan composition for one database engine/session factory, Google OIDC provider, OIDC transaction service, session service, and CSRF service per app lifespan.
- Added provider shutdown and engine disposal, with cleanup after partial startup failure.
- Kept module import and `create_app()` free of settings loading, database connections, and Google requests. No authentication routes, cookies, user provisioning, migrations, or frontend/AI features were added.

## Configuration and operations

Required environment names, formats, local generation commands, startup validation, production injection guidance, and rotation procedure are documented in `SECURITY_DESIGN.md` and `.env.example`.

- PKCE keys are ordered current-first; older configured keys are decrypt-only through the existing `MultiFernet` behavior. Retain old keys until 10-minute OIDC transactions expire.
- CSRF keys must contain at least 32 bytes. The configured active key is used for new tokens; every configured previous key has an explicit timezone-aware expiry no more than 12 hours ahead.
- Production frontend Origins must use HTTPS. HTTP is limited to the documented local development hostnames.
- Missing or malformed runtime configuration fails during startup with fixed safe errors. No key generation occurs at startup.

## Verification evidence

- Focused authentication/OIDC suite: **111 passed**, one Starlette deprecation warning.
- Full backend suite: **168 passed, 2 skipped**, one Starlette deprecation warning. The skipped tests require `PROOFTEST_TEST_DATABASE_URL`.
- `ruff check .`: passed.
- `ruff format --check .`: passed.
- `git diff --check`: passed.
- Runtime tests verified settings validation, key stability across separate app instances, CSRF previous-key validation, secret redaction, no database connection/provider request on health startup, dependency isolation, and resource cleanup.

The PostgreSQL-only concurrency tests were not exercised because the dedicated test database URL was not configured. No live Google or database service was contacted by the runtime-configuration tests.

## Remaining boundaries

Authentication routes, user provisioning, session-cookie handling, authenticated CSRF/Origin enforcement, logout, rate limiting, and transaction cleanup remain future work. A production secret-delivery service and operational key-rotation ownership remain deployment decisions. The existing Starlette/httpx TestClient deprecation warning remains unresolved.
