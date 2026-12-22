# Authenticated browser tests

Run the local browser suite from the repository root:

```powershell
.\.venv\Scripts\python.exe scripts\run_playwright_e2e.py
```

The runner prompts with `getpass`, validates `localhost:5433/prooftest_test`, and performs a read-only schema/revision preflight before starting either service. It starts the FastAPI app on port 8000 and Vite on port 5175, then stops only those child processes. If either port is occupied, it stops without terminating the occupying process. The database must already be migrated to `20261112_0002`; the runner never migrates or creates tables.

Browser tests use generated users and sessions issued by the existing identity and session services. Session credentials pass through an authenticated loopback-only in-memory channel and are not saved in Playwright storage state. Each run uses a unique user, disables AI, and removes only that run's exact users, sessions, analyses, and any usage rows linked to those analyses. Artifacts are written to a unique temporary directory outside the repository.

The suite does not authenticate with Google or simulate a Google callback. It verifies application sessions, CSRF, analysis, history, report downloads, ownership, expiry, and logout.
