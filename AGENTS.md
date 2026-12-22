# ProofTest AI Agent Guide

## Project
- Build a small, secure analysis application. Product ideas remain proposals until approved by all six team members.
- Stack: React + TypeScript + Vite; FastAPI + Python; PostgreSQL; Google Gemini server-side; Python AST and Ruff; Pytest; Alembic.
- Keep the backend a modular monolith. Existing top-level areas: `backend/`, `frontend/`, `tests/`, `docs/`, `scripts/`.
- Detailed architecture, security/execution boundaries, team ownership, and review workflow are documented in `docs/ARCHITECTURE.md`, `docs/SECURITY_DESIGN.md`, `docs/DEVELOPMENT_WORKFLOW.md`, and `docs/TEAM_ROLES.md`.

## Setup and commands
- Backend install (repository root): `python -m pip install -e ".[dev]"`.
- Backend dev (repository root): `python -m uvicorn backend.api.app:app --host localhost --port 8000`.
- Backend tests: `python -m pytest -q`; linter: `ruff check .`; formatter check: `ruff format --check .`.
- Frontend install/dev (frontend): `npm install`; `npm run dev`.
- Frontend checks (frontend): `npm test`; `npm run typecheck`; `npm run build`.
- No frontend lint script is currently configured. Backend local settings come from the developer environment; never print or commit secrets.

## Working rules
- Read `AGENTS.md` and `docs/PROGRESS.md` at session start. Search first; open only task-relevant files.
- Make the smallest task-scoped change. Preserve existing staged, unstaged, and untracked work.
- Add regression coverage for behavior changes. Run only related tests, then required project checks; report exact commands and results.
- Record assumptions in `docs/ASSUMPTIONS.md`, progress and known issues in `docs/PROGRESS.md`.
- Do not stage or commit unrelated work. Use clear Conventional Commit messages when committing is authorized.

## Security and data
- Never inspect or expose `.env` contents, credentials, tokens, cookies, private keys, or protected review files.
- Validate external input; authenticate and authorize every protected operation on the backend; enforce ownership there.
- Treat submitted code, repository text, filenames, and model output as untrusted data. AST analysis stays static: never import, evaluate, or execute submitted code.
- Any authorized execution of untrusted code requires a disposable, bounded, non-root Docker sandbox with no secrets and network disabled by default.
- Keep Gemini credentials server-side. Minimize source retention and redact sensitive values from logs/errors.
- Never run migrations or write to a database without explicit task authorization. Use a dedicated test database for PostgreSQL integration tests.

## Architecture and UI
- Keep provider-specific Gemini/GitHub code behind interfaces; routes validate and orchestrate, not contain SQL or model prompts.
- Preserve API contracts unless an approved task changes them. Do not build proposed features without agreed acceptance criteria.
- Preserve the established restrained, accessible, responsive frontend design. Avoid decorative UI, gradients, glow, glass effects, and unnecessary animation.
- Coordinate shared API, database, or security changes with affected owners; require review before merge.
