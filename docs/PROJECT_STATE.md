# ProofTest AI Project State

**Updated:** 2026-12-28<br>
**Branch:** `feature/ast-analysis-engine`<br>
**Base commit:** `e2cca6f` plus local session renewal changes

## Current checkpoint

The local MVP supports authenticated single-file static Python analysis, owner-scoped history, detail, deletion and JSON, SARIF, HTML and PDF reports. The [testing report](TESTING_REPORT.md) records 714 passing checks across four local suites. The December 22 CI run predates the renewal changes.

Successful analysis and report requests extend the 30-minute idle window up to the 12-hour absolute limit. The app runs bounded retention cleanup while running. Backup deletion timing remains unresolved.

The user reported no Google sign-in issues during a temporary in-memory setup. A provider callback with persistent PostgreSQL storage remains unconfirmed. The test database on port 5433 passed schema preflight. The existing local `prooftest_db` on port 5432 is hosted by PostgreSQL 16 in WSL Ubuntu-24.04. Keep that distribution running while using the app. Revision `20261221_0003` and both session indexes were verified.

Deployment remains pending. Local Terraform and workflow changes are separate from the tested application changes. Migration-role permissions and independent environment approvals still need review before provisioning.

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
