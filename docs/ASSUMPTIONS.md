# Assumptions

- The repository is an active project, not an empty scaffold; existing implementation and user changes must be preserved.
- Stack and commands were taken from the existing Python project manifest, Vite package scripts, frontend README, and prior verified project reports.
- The backend development command `python -m uvicorn backend.api.app:app --host localhost --port 8000` is a candidate inferred from the app entry point and Uvicorn dependency; it has not been validated here as the current local startup procedure.
- PostgreSQL test fixtures read `PROOFTEST_TEST_DATABASE_URL`, reject the configured application database, and require pre-migrated schema. They do not themselves enforce the exact `localhost:5433/prooftest_test` target. The interactive runner enforces that target before pytest; the user reports it succeeded on Windows. The assistant execution environment could not provide input to `getpass`.
- A local Google OAuth flow requires valid authorized localhost configuration; no credentials or `.env` contents were inspected.
- Test counts, database revision/table state, and the successful cleanup-test and PostgreSQL integration-suite runs recorded in `docs/PROGRESS.md` are user-reported results, not independently rerun during this documentation update.
- The cleanup test's `finally` clause is scoped to its generated usage-record UUIDs; historical orphan rows from earlier runs are not assumed to have been removed.
- Product scope beyond existing implementation remains a proposal pending approval by all six team members.
