# ProofTest AI Project State

**Updated:** 2026-12-21<br>
**Branch:** `feature/ast-analysis-engine`<br>
**HEAD:** `5ca9660 feat: enforce analysis quotas and retain failed attempts`

## Current checkpoint

The core local MVP is implemented: authenticated single-file static Python analysis, analysis history/detail/deletion, and four report formats. The full local authenticated Playwright runner has completed successfully using synthetic users and sessions. This does not verify the real Google OAuth callback.

Retention timestamps and read-time expiry checks exist, but scheduled physical deletion and backup deletion behavior remain pending. Production secret delivery, deployment architecture, monitoring, rollback, and incident-response ownership are also pending. **This project is not production-ready.**

The remaining immediate verification is a controlled real Google OAuth callback check. The synthetic E2E run does not replace that provider-level verification.

## Historical checkpoint (2026-11-15)

The repository contained the M1–M9 backend implementation, the M10 frontend foundation, and the M11 analysis, results, history, and persistent-detail workflows. The statements below describe that historical checkpoint and are superseded by the current status above.

The UTC normalization change is implemented in `backend/api/analyses.py`: naive database timestamps receive UTC, and aware timestamps are converted to UTC. SQLite/unit coverage passes. The PostgreSQL regression test is present but has not executed because `PROOFTEST_TEST_DATABASE_URL` is not configured. The full backend suite passes locally, with PostgreSQL-only tests skipped.

At that checkpoint, M12 was **IMPLEMENTED, NOT VERIFIED**. Its remaining acceptance evidence was:

1. Run the PostgreSQL timestamp regression test against a dedicated, pre-migrated test database (never the application database).
2. Restart the backend with the current source once a valid application runtime is available.
3. Use an authenticated browser session; the connected browser currently receives `401` from `/auth/csrf`.
4. Perform one controlled live analysis after those prerequisites pass and verify `201` plus persistent retrieval.

## Repository state and safeguards

The 2026-11-15 checkpoint recorded its then-current working-tree state. Do not use that historical file list as a description of the current Git state.

## Roadmap interpretation

The source-of-truth roadmap is a 24-week sequence, not a set of milestones named M12–M24. Weeks 13–16 have local synthetic authenticated E2E evidence; real Google OAuth callback verification remains outstanding. GitHub authorization, Gemini model/pricing/secret delivery, and AWS service/cost/rollback choices remain unresolved. Do not enable those integrations, provision infrastructure, or change product/security scope without the required approval.

See `IMPLEMENTATION_PROGRESS.md`, `TECHNICAL_DECISIONS.md`, and `TESTING_REPORT.md` for current evidence and gates.
