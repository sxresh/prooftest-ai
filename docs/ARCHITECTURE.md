# ProofTest AI Architecture (Proposed)

> **Status:** Architecture proposal aligned to the team-approved MVP in `MVP_DECISIONS.md`. The MVP scope, synchronous workflow, PostgreSQL history, authentication requirements, and no-execution boundary are approved. Google OIDC and its authorization-code/PKCE identity flow are approved; provider integration remains under implementation. Other details labeled **PROPOSED** are not team approvals. This document describes design, not implemented behavior.

## Goals and scope assumptions

The approved MVP is one authenticated workflow to analyze a single Python file, return deterministic AST/Ruff findings, retain a small personal history in PostgreSQL, and optionally request separate advisory Gemini assistance. Text input is the first implementation slice; GitHub input remains optional until its read-only authorization is implemented. The MVP does not execute submitted code, generated tests, or repository commands; it has no project grouping, GitHub write-back, queue, or background processing.

## System architecture

Use one React/TypeScript frontend and one FastAPI/Python backend backed by PostgreSQL. The backend is a modular monolith: one deployment with explicit internal module boundaries. Gemini and GitHub integrations are backend-only adapters. Python AST and Ruff provide static analysis. The API calls the existing analysis engine synchronously; it does not import or execute submitted source. The five-second static-analysis limit is aggregate across AST and Ruff, followed by a separate 20-second full-operation ceiling. Docker remains outside the MVP and would only be a future approved execution boundary. AWS is the approved deployment platform, but no AWS services are selected here.

```mermaid
flowchart LR
    U[User] -->|HTTPS, JSON| FE[React + TypeScript frontend]
    FE -->|Versioned API| API[FastAPI API and application services]
    API --> AUTH[Authentication and authorization boundary]
    API --> GHAD[Optional GitHub read-only adapter]
    API --> ANA[Static analysis: Python AST + Ruff]
    API --> AG[Bounded LangGraph workflows]
    API --> DB[(PostgreSQL)]
    AUTH --> OIDC[Google OIDC provider (approved; integration in progress)]
    AUTH --> DB
    GHAD --> GH[GitHub API]
    AG --> GEM[Gemini API]
    ANA --> RES[Normalized findings]
    RES --> AG
    API -. excluded from MVP .-> BOX[Future disposable restricted Docker sandbox]
    BOX -. future only .-> RES
```

The diagram shows conceptual calls, not a required deployment topology. Analysis should work statically without Docker. The initial workflow must not execute generated tests or automatically write to a user's GitHub repository.

## Modular monolith modules

| Module | Responsibilities | Boundary |
| --- | --- | --- |
| `api` | FastAPI routing, boundary validation, dependency wiring, HTTP error mapping | Calls application services; contains no analysis, prompt, or SQL logic |
| `integrations` | Optional, explicitly authorized GitHub file access | GitHub-specific calls stay behind an adapter; tokens remain server-side; no project grouping or write-back |
| `analysis` | Parse source with Python `ast`, run configured Ruff checks, normalize findings and source locations | Never imports or evaluates submitted code |
| `agents` | Bounded LangGraph workflow, Gemini adapter, allowed tools, output validation | Model output is untrusted; no direct privileged mutations or code execution |
| `verification` | Proposed test discovery and verification result models | Any execution requires the approved isolated Docker boundary; no host execution |
| `persistence` | PostgreSQL user references, sessions, analyses, findings, suggestions, and migrations | Owns persistence details; modules use explicit interfaces; no `projects` table in the MVP |
| `security` | OIDC callback/session validation, CSRF, principal checks, ownership, secret handling | Enforced on the backend for every protected operation |

**Persistence tooling:** synchronous SQLAlchemy 2.x, psycopg 3, and Alembic are implemented. **Approved identity design:** Google OIDC Authorization Code Flow with `state`, `nonce`, and PKCE; identities map by canonical issuer plus subject. The approved browser-session design uses a random opaque application session ID in a `Secure; HttpOnly; SameSite=Lax` cookie, stores only a session-ID hash and lifecycle metadata in PostgreSQL, and uses session-bound CSRF protection. Provider adapter and route implementation are milestone work; Google is not an unresolved provider selection.

These are logical boundaries, not a mandate to create a package for every row before it has real code. Avoid circular imports, direct access to another module's private internals, an extra service layer without a use case, and distributed infrastructure without demonstrated need.

## Component interactions

1. The frontend submits a typed request to the versioned API. It never receives Gemini or GitHub credentials.
2. The API enforces body and source limits, validates the request, establishes the authenticated principal, and applies owner checks to analysis resources. The MVP has no project ownership or project grouping.
3. The application service obtains only the requested source. GitHub access, if used, is explicit and least-privileged. Repository text remains untrusted data.
4. The analysis module uses AST and controlled Ruff checks to produce normalized findings without importing the source. The API calls it synchronously. A single monotonic five-second deadline covers AST plus Ruff; the separate full API operation limit is 20 seconds.
5. A bounded LangGraph workflow may receive selected source context and findings and ask Gemini to explain findings or propose test ideas. It validates and labels results as advisory.
6. Completed results are persisted in PostgreSQL before the `201` response and retained for the approved provisional 30-day period. Do not persist raw source, full repositories, prompts, or credentials. Analysis and finding IDs are **PROPOSED** opaque UUIDv4 values with `an_` and `fd_` response prefixes.
7. Executing any source, test, or build step is out of the initial workflow. If later approved, the verification module requests a disposable Docker sandbox with no secrets, restricted mounts, network disabled by default, and resource/time limits.

The MVP uses a direct synchronous modular workflow. Queues, caches, microservices, vector databases, project grouping, and distributed agent workers are excluded unless a measured requirement and required team approval justify a future scope change.

## Approval and unresolved decisions

The MVP scope and architecture baseline are approved by all six members in `MVP_DECISIONS.md`; do not reopen those decisions here. Google OIDC, issuer-plus-subject identity, and the session design are approved; provider integration, routes, and environment-specific configuration are implementation work. SQLAlchemy/psycopg/Alembic and the API contract have been selected and implemented. Remaining technical work includes GitHub read-only authorization before enabling GitHub input, AWS service topology, observability, and operational controls. Docker execution remains excluded from the MVP.
