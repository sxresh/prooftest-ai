# Testing Report

## Local verification on 2026-12-28

Base commit `e2cca6f` with local session renewal changes. All four runs exited successfully.

| Suite | Passed | Evidence |
|---|---:|---|
| Backend excluding the two PostgreSQL modules | 545 | 21.68 s, including Windows PDF tests. One Starlette TestClient deprecation warning. |
| PostgreSQL test modules | 22 | 3.36 s, dedicated `prooftest_test` on loopback port 5433 at `20261221_0003`. |
| Frontend | 141 | Zero failures or skips. TypeScript and production build passed separately. |
| Chromium Playwright | 6 | Successful suite exit, schema preflight and cleanup verified. Six scenarios in the spec. |
| **Total** | **714** | Separate local runs. No additional count for the overlapping 300-test focused run. |

Ruff lint and format checks passed for backend and tests. The production build used an isolated output directory. No migrations were run. The [December 22 CI run](https://github.com/sxresh/prooftest-ai/actions/runs/51064769550) verified the base commit including Docker build, liveness and database readiness.

### Session renewal review

The regression test first reproduced unchanged expiry after a successful submission. With a controlled clock it then verified renewal on create, history, detail, JSON download and deletion, rejection at expiry, and unchanged expiry after CSRF bootstrap, denied writes, validation errors and missing resources. A second test verifies that a renewal storage error preserves a completed write and logs a generic warning.

The route wrapper revalidates the session after a 2xx response is built. The service guards against revocation, expiry and shortening a later expiry. Each success adds a database transaction. Renewal is best effort, so an outage may leave the earlier deadline in effect. Keep future public or background polling routes outside these routers unless they should extend idle time.

Playwright covered login redirects, dashboard and workspace, analysis and report downloads, CSRF and ownership, expired sessions and logout. It used generated sessions. The controlled-clock API test provides the rolling-expiry evidence. The user reported successful manual sign-in with temporary storage. Persistent Google login remains unverified.

### Commands from the repository root (PowerShell)

Use the project virtual environment and configure the dedicated test URL only for the PostgreSQL test process. The browser runner prompts separately.

```powershell
python -m pytest -q --tb=short --ignore=tests/test_analyses_postgres.py --ignore=tests/test_oidc_transactions_postgres.py --basetemp (Join-Path $env:TEMP ("prooftest-regression-"+[guid]::NewGuid()))
python -m pytest -q --tb=no --show-capture=no tests/test_analyses_postgres.py tests/test_oidc_transactions_postgres.py
ruff check backend tests
ruff format --check backend tests
Push-Location frontend
npm test
npm run typecheck
npm run build -- --outDir (Join-Path $env:TEMP ("prooftest-build-"+[guid]::NewGuid()))
Pop-Location
python -m scripts.run_playwright_e2e
```

## Historical audit

**Date:** 2026-11-15<br>
**Scope:** Read-only project audit and local M12 verification. No application code was changed during this audit.

## Local checks

| Command | Result |
|---|---|
| `\.venv\Scripts\pytest.exe tests/test_analyses.py -q -k utc_timestamp` | 4 passed, 52 deselected |
| `\.venv\Scripts\pytest.exe -q` | 297 passed, 7 skipped |
| `\.venv\Scripts\ruff.exe check backend tests` | Passed |
| `\.venv\Scripts\ruff.exe format --check backend tests` | 41 files already formatted |
| `npm test` (from `frontend/`) | 91 passed, 0 failed |
| `npm run typecheck` (from `frontend/`) | Passed |
| `npm run build` (from `frontend/`) | Passed; Vite production bundle generated |
| `git diff --check` | Passed (Git emitted line-ending normalization warnings only) |

The seven backend skips are PostgreSQL integration tests. `PROOFTEST_TEST_DATABASE_URL` is not configured. The PostgreSQL regression exists in `tests/test_analyses_postgres.py`; it was not verified against PostgreSQL. The application database must not be used as the test database.

## Live/runtime checks

- Connected browser was on `/login`; a status-only `GET /auth/csrf` returned `401`. No token or response body was recorded.
- No process was listening on port 8000 at the time of the audit.
- No analysis request was submitted; no analysis data was created or deleted.
- Consequently, backend restart, authenticated CSRF verification, live HTTP 201, PostgreSQL persistence, and history retrieval remain unverified.

## Limitations

The frontend checks are automated local tests/build checks, not a live authenticated browser E2E run. PostgreSQL-specific behavior remains unverified until a dedicated isolated test database is configured. Do not treat these results alone as release or production-readiness evidence.

### Frontend verification rerun — 2026-12-17

Command: `npm test` (run from `frontend/`). Result: **99 passed, 0 failed**. The suite uses Node’s test runner and includes screen-render checks; this is not browser-level E2E verification. An initial sandboxed attempt was blocked by Node’s `spawn EPERM`; the successful rerun completed outside the sandbox.
