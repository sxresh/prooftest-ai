# ProofTest AI frontend

React and TypeScript app for the public product pages and authenticated M10 workspace. The visual system uses the approved Plum Black (`#1B151F`), Pure White (`#FFFFFF`), and Ember Orange (`#F16C31`) tokens in `src/index.css`.

## Run locally

Requirements: Node.js 22.12+ (Node 24 recommended) and npm.

```powershell
cd frontend
npm install
npm run dev
```

Vite listens at `http://localhost:5173` and proxies `/auth` and `/api` to `http://localhost:8000`. The backend must be running for authentication. Its exact `PROOFTEST_FRONTEND_ORIGINS` allowlist must contain `http://localhost:5173`; configure that through the backend's existing local environment setup. The frontend does not read or change backend secrets/configuration.

To use a separately hosted API, set `VITE_API_BASE_URL` in an ignored `.env.local` file to the API origin. Cookie credentials are included in API requests. Production deployments should use the approved same-origin/session design or configure exact HTTPS origins in the backend.

## Checks

```powershell
npm test
npm run typecheck
npm run build
```

The production build runs TypeScript project checks before Vite bundles the app. The landing page includes an illustrative static analysis finding; it is not produced from live user code.

## M10 routes

- `/` — public landing page
- `/how-it-works` — analysis and privacy explanation
- `/login` — starts the existing Google OIDC flow through `GET /auth/login`
- `/app` — protected overview; checks the HttpOnly session through `GET /auth/csrf`
- `/app/new-analysis` — implemented code-analysis workspace; submits code through the existing analysis API
- `/app/results` — displays the current analysis result
- `/app/history` — lists the authenticated user’s saved analyses and supports deletion
- `/app/history/:analysisId` — loads and displays a saved analysis detail
- `/app/settings` — displays account and session-security information; personal preferences are incomplete
- `/app/findings` — incomplete placeholder; a separate findings workspace is not implemented

The session cookie remains HttpOnly. The browser never reads it: it includes credentials on requests, keeps the returned CSRF token in memory, and sends it in `X-CSRF-Token` on `POST /auth/logout`. An unauthenticated session is redirected to `/login`; API errors are shown as safe messages.
