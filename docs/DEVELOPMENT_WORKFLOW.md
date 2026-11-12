# ProofTest AI Development Workflow (Proposed)

> **Status:** Workflow proposal consistent with `AGENTS.md`. Product scope and expected product behavior remain proposed until all six team members approve them.

## Development lifecycle

1. Agree on a small task and acceptance criteria. Until all six members approve product scope and expected behavior, label related requirements as proposals.
2. Identify the primary owner, backup, affected module/API/database boundaries, security and data impact, and verification needed.
3. Inspect repository state and current contracts. Coordinate shared interface changes with affected owners before parallel work.
4. Implement the smallest approved vertical slice. Keep route handlers thin, validate inputs at boundaries, and avoid speculative infrastructure.
5. Add or update tests and documentation with behavior. Run relevant formatter, linter, and tests; inspect the staged diff for secrets and unrelated files.
6. Open a focused pull request, request review, address comments, and merge only after approval and required CI checks pass.

## Git branches and commits

- `main` is the canonical default branch and should remain releasable. Start short-lived branches from the latest `main`, such as `feat/analysis-summary`, `fix/github-auth`, or `docs/security-design`.
- Do not commit directly to `main`, force-push shared branches, or rewrite another contributor's published history.
- Use focused Conventional Commit messages, for example `docs: add proposed architecture`.
- Do not commit secrets, `.env` files, local databases, build output, virtual environments, or user repository contents.

## Pull requests and code review

Every change goes through a pull request. Include purpose, scope, rationale, testing performed and results, security/data impact, and follow-up decisions. Link an issue when one exists. Keep changes reviewable and separate unrelated work.

Require at least one reviewer who did not author the change. Request affected module owners for shared contracts or cross-boundary changes. Review correctness, ownership boundaries, tests, documentation, secret handling, validation, and execution isolation. Resolve comments or document the decision. Merge only after approval and required CI success; squash merge is preferred unless the team agrees otherwise.

## Proposed CI/CD workflow

GitHub Actions is the proposed CI platform. Exact workflow files, tool commands, triggers, and branch protection settings are not yet selected; do not create them as part of this architecture phase.

Proposed pull-request checks:

- Run Ruff checks and Pytest for Python changes using the project's pinned configuration once established.
- Run the frontend's documented type-check, lint, and test commands once tooling is selected.
- Keep CI deterministic. Use fakes or non-sensitive fixtures instead of live Gemini, GitHub, or AWS calls.
- Do not expose secrets to untrusted pull-request code. Never run submitted code on the CI host; any approved execution test must use a properly restricted disposable sandbox.
- Report check status to the PR; require relevant checks before merge.

Proposed delivery: deployments target AWS only after team approval of deployment architecture, cost limits, and rollback procedure. A merge to `main` may build a deployable artifact; staging/production promotion, approvals, and triggers remain undecided. No AWS provisioning or deployment is authorized by this document.

## Decisions requiring approval

Confirm CI triggers and required checks, frontend test tooling, branch protection settings, artifact/image policy, AWS environments and promotion gates, release cadence, and rollback/incident ownership.
