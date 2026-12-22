# Testing Report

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
