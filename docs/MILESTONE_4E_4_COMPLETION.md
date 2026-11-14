# Milestone 4E.4 — Google OIDC Provider Integration

**Status:** Ready for team acceptance; not yet accepted.

## Objective and scope

Implement and verify the backend Google OIDC provider adapter for the approved Authorization Code Flow with PKCE S256. This milestone covers provider metadata discovery, authorization URL construction, authorization-code exchange, and ID-token verification. It does not implement authentication routes, user provisioning, session issuance, or application integration.

## Implemented capabilities

- Loads Google OIDC client configuration from environment-backed settings.
- Fetches and validates provider metadata and constrains authorization, token, and JWKS endpoints to their expected HTTPS Google hosts.
- Builds an authorization URL using the transaction's state, nonce, and PKCE S256 challenge, with the minimal `openid` scope.
- Exchanges an authorization code using the consumed transaction's PKCE verifier and returns only the verified issuer/subject identity.
- Parses and caches RSA JWKS keys, refreshes for unknown key IDs, and supports key rotation.

## Security controls

- Restricts ID-token verification to RS256 and validated RSA signing keys; validates signature, issuer, audience/authorized party, expiry, issued-at time, subject, and nonce against the consumed transaction.
- Uses TLS verification, explicit connection/read/write/pool timeouts, bounded discovery/JWKS/token response sizes, no redirects, no retries, and no inherited proxy environment settings.
- Limits authorization-code and ID-token input sizes. Provider failures use fixed safe errors and do not return raw response details.
- Keeps the client secret in server-side settings with representation redaction; browser-facing tokens and session handling are outside this adapter milestone.
- Applies a per-`kid` negative-cache cooldown of 30 seconds using monotonic time, with a maximum of 256 remembered IDs. Negative suppression applies only while JWKS data is fresh. Expired or non-cacheable JWKS data triggers refresh despite a negative entry. Unknown keys remain rejected, and generation tracking plus the JWKS lock coalesce concurrent refreshes.

## Verification evidence

The following results were reported from local PowerShell verification:

- Google OIDC tests: **56 passed**.
- Full backend suite: **145 passed, 2 skipped**. The skipped tests are PostgreSQL integration tests requiring `PROOFTEST_TEST_DATABASE_URL`.
- Ruff check: **passed**.
- Ruff format check: **passed**.
- One Starlette deprecation warning concerning `httpx` use with `starlette.testclient`.

## Remaining limitations and follow-up

- Authentication routes, user provisioning, session issuance, CSRF/logout endpoint integration, and protected application operations are not implemented.
- The provider client has per-operation HTTP timeouts but no separate total-operation deadline. Add a total deadline as a hardening follow-up.
- The reported test results have not been independently reproduced in this record.

## Acceptance

Milestone 4E.4 is **ready for team acceptance** based on the implementation and local verification evidence above. It is **not recorded as accepted**; no team approval is inferred by this document.
