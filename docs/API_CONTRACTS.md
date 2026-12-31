# ProofTest AI API Contracts

> **Status:** This document separates approved MVP behavior from the proposed HTTP contract. `MVP_DECISIONS.md` is authoritative. The health endpoint and `GET /auth/login`, `GET /auth/callback`, `GET /auth/csrf`, and `POST /auth/logout` are implemented. Analysis, history, and deletion endpoints remain unimplemented.

## Conventions and approved behavior

- Versioned API prefix: `/api/v1`. JSON uses UTF-8 and `snake_case`.
- Every analysis/history operation requires an authenticated user, with ownership enforced by the backend. Google OIDC login, callback, session issuance, CSRF bootstrap, and logout are implemented; protected analysis/history routes remain unimplemented. See **Approved authentication contract** below.
- The initial source input is one UTF-8 source file in Python, Java, C, C++, Go, JavaScript or TypeScript. The request body limit is 12 MiB + 8 KiB; source limits are 2 MiB and 50,000 lines. Result limits are 100 findings, 10 suggestions, and 256 KiB total response size, with bounded messages.
- Analysis is synchronous. The aggregate AST-plus-Ruff wall-clock deadline is five seconds. The full API operation has a separate twenty-second deadline. The analysis engine currently has separate AST and Ruff timeout settings; integration must enforce the aggregate requirement.
- Static findings are deterministic and retain rule/origin provenance. AI suggestions are separate, advisory output. AI assistance is opt-in, defaults to `false`, and static analysis remains available without Gemini.
- Never return or persist submitted source, credentials, stack traces, raw provider responses, or internal exception details. Do not execute submitted code.
- **Approved request quotas (implemented in Milestone 9):** 5 requests per user in any rolling 60-second window and 60 per user per UTC calendar day. Every authenticated analysis POST is evaluated before body parsing/validation; an admitted request is counted exactly once, including malformed, oversized, unsupported, timed-out, and failed requests. Over-quota requests return `429 rate_limit_exceeded` without another counted attempt. Failed-attempt metadata is retained for 24 hours; completed results are retained for 30 days. PostgreSQL serializes per-user admission through a lock on the authenticated user row. AI quotas (20 assisted analyses per user per day and 100 calls application-wide per day) and the provisional $10 monthly spend ceiling remain future AI-release controls. Do not change these approved ceilings.
- At most one analysis may be active per user. A concurrent request while that user's analysis is already processing returns `409 analysis_already_active`. Quota rejection for either the rolling-minute or UTC-daily limit returns `429 rate_limit_exceeded`.

## Endpoints

| Method and path | Purpose | Approval / response |
| --- | --- | --- |
| `GET /health` | Liveness response without secrets | Implemented: `200` and `{"status":"ok"}` |
| `POST /api/v1/analyses` | Synchronously analyze a text Python file | **Approved:** successful synchronous analysis returns `201 Created`. Other status/error mappings below remain proposed unless explicitly marked approved |
| `GET /api/v1/analyses` | List the authenticated user's completed analysis history | Owner filtering is approved; pagination parameters and item shape are **PROPOSED** |
| `GET /api/v1/analyses/{analysis_id}` | Retrieve an owned completed analysis and its findings/suggestions | Ownership is approved; `200`/`404` behavior is **PROPOSED** |
| `DELETE /api/v1/analyses/{analysis_id}` | Delete an owned analysis and its findings/suggestions | Deletion and cascade behavior are approved; `204`/`404` behavior is **PROPOSED** |

Do not add project, code-execution, GitHub write-back, Gemini, or background-job endpoints in this milestone. Failed-attempt rows are internal quota/accounting metadata and are not successful history entries.

## Milestone 6 create-analysis request schema

Milestone 6 uses the existing strict Pydantic `AnalysisRequest` and `AnalysisSourceRequest` models in `backend/api/schemas.py` as the starting request contract. Strict validation rejects extra fields and implicit type coercion. The approved input is one UTF-8 source file in Python, Java, C, C++, Go, JavaScript or TypeScript. The body is capped at 12 MiB + 8 KiB before JSON parsing; the source is limited to 2 MiB UTF-8 and 50,000 lines. `filename` must be a safe relative path with a supported extension of 1–512 characters. The request fields are:

- `source.kind`: exactly `"text"`.
- `source.filename`: safe relative path with a supported extension, 1–512 characters.
- `source.source_text`: valid Unicode text, at most 2 MiB when UTF-8 encoded and at most 50,000 lines.
- `include_ai_explanation`: strict boolean, default `false`.

The body cap is a request-boundary limit; Pydantic source validation alone does not limit the complete HTTP body before it is parsed. Exact error codes for malformed JSON and invalid request envelopes remain subject to the error mapping below.

```json
{
  "source": {
    "kind": "text",
    "filename": "example.py",
    "source_text": "def add(a, b):\n    return a + b\n"
  },
  "include_ai_explanation": false
}
```

**Approved request handling:** authenticate and evaluate quota before reading/parsing/validating the body. Record an admitted attempt once before body validation, including malformed JSON and oversized bodies. Over-quota requests receive `429` without another attempt row. Failed-attempt rows retain only approved safe metadata for 24 hours and never `source_text`. The ASGI body cap is enforced while the route reads bytes, after authentication and quota admission but before JSON parsing. Source syntax errors are valid text input to the static analyzer, not malformed request envelopes.

## Milestone 6 successful response schema

Milestone 6 uses the existing strict Pydantic `AnalysisResponse` as the starting success schema. A successful synchronous request returns `201 Created` with a completed analysis. The model requires: nonempty string `request_id` and `analysis_id`; `status="completed"`; UTC-aware `created_at` and `completed_at`; `filename` (1–512 characters); `ruff_status` from the documented status enum; nullable `ruff_message` (maximum 500 characters); `findings_truncated`; at most 100 `findings`; at most 10 `suggestions`; and `ai_assistance` with status `not_requested`, `completed`, or `unavailable` and nullable `code` (maximum 80 characters). The serialized response is at most 256 KiB.

Each finding has `finding_id`, `category="static_analysis"`, `rule_id` (1–32 characters), `origin` (`python_ast`, `ruff`, or `analysis_engine`), `title` (1–120 characters), `message` (1–500 characters), severity (`info`, `warning`, or `error`), `file_path` (1–512 characters), positive `line_start`, equal `line_end`, positive `column_start`, and nonempty `source_location`. Each suggestion has nonempty `suggestion_id`, `text` (1–2,000 characters), `advisory=true`, and `model_identifier` (1–120 characters). Suggestions remain separate from deterministic findings; their approved shape and `sg_` prefix are recorded below. The existing schema checks nonempty IDs but does not enforce `an_`, `fd_`, or `sg_` prefixes. The `an_` and `fd_` UUID prefixes remain recommendations; implementation must follow the separately approved `sg_` suggestion prefix.

`request_id` identifies the HTTP request; it is not an `analysis_id`. Never include submitted source text, credentials, raw provider responses, or internal exceptions in a response.

```json
{
  "request_id": "req_0a89...",
  "analysis_id": "an_550e8400-e29b-41d4-a716-446655440000",
  "status": "completed",
  "created_at": "2026-11-12T10:30:00Z",
  "completed_at": "2026-11-12T10:30:01Z",
  "filename": "example.py",
  "ruff_status": "completed",
  "ruff_message": null,
  "findings_truncated": false,
  "findings": [
    {
      "finding_id": "fd_550e8400-e29b-41d4-a716-446655440001",
      "category": "static_analysis",
      "rule_id": "AST100",
      "origin": "python_ast",
      "title": "Function 'add' has no docstring",
      "message": "Add a docstring describing the function's purpose and behavior.",
      "severity": "info",
      "file_path": "example.py",
      "line_start": 1,
      "line_end": 1,
      "column_start": 1,
      "source_location": "example.py:1:1"
    }
  ],
  "suggestions": [],
  "ai_assistance": {
    "status": "not_requested",
    "code": null
  }
}
```

Mapping: engine `source_name` supplies the filename/path; each finding maps its `rule_id`, `origin`, `title`, `description` to `message`, `severity`, line, column, and source location. The engine supplies one line per finding, so `line_start` and `line_end` are equal. Include `findings_truncated` so the response reports the engine's finding ceiling. Do not combine AI output with deterministic findings.

**Team-approved suggestion structure:** As part of the finalized API contract approved by all six team members, suggestions are advisory AI output, separate from deterministic static-analysis findings, and carry AI model provenance. The public fields are `suggestion_id`, `text`, `advisory`, and `model_identifier`; `advisory` must always be `true`. Suggestion IDs use the approved `sg_` prefix. This approval is recorded in `MVP_DECISIONS.md`; no individual names or dates are recorded.

```json
{
  "suggestion_id": "sg_550e8400-e29b-41d4-a716-446655440002",
  "text": "Consider adding a test for the empty-input case.",
  "advisory": true,
  "model_identifier": "gemini-model"
}
```

**Milestone 6 AI behavior:** the externally visible AI states are `not_requested`, `completed`, and `unavailable`; database state `pending` is internal. If `include_ai_explanation=false`, return `status="not_requested"` and `code=null`. If it is `true`, Milestone 6 still performs static analysis normally, makes no AI provider call, returns no suggestions, and sets `status="unavailable"` with fixed reason code `ai_not_enabled` (AI assistance is not enabled in this release). This does not imply AI analysis occurred. Later provider failure, quota, and reservation reason codes remain subject to the Part 3 contract and must not be conflated with `ai_not_enabled`.

The response is a strict allowlist of documented fields. It must never serialize source text, credentials, authorization data, raw provider responses, stack traces, worker details, or internal exceptions. `ruff_message` and finding/suggestion text must be bounded and sanitized.

## Failed attempts, quotas, and errors

**Approved accounting:** Authenticate first, then evaluate quota before body parsing/validation. Every under-quota authenticated POST is recorded once before validation, including malformed JSON and oversized bodies. Unsupported, timed-out, and other failed admitted attempts also count once. Retain failed-attempt metadata for 24 hours; do not persist source text. A request rejected because quota is already exceeded receives `429` and is not inserted as another counted attempt. Failed-attempt rows are not successful history records and are not listed in successful analysis history.

The approved request quotas are 5 per user in a rolling 60-second window and 60 per user per UTC calendar day.

Other status mappings below remain proposals where not otherwise finalized. Successful synchronous POST `201 Created`, quota-exceeded `429 rate_limit_exceeded`, and active-analysis conflict `409 analysis_already_active` are approved. **Syntax errors are finalized for this contract:** valid text with Python syntax errors returns `201 Created` and persists a completed analysis containing a `PY-SYNTAX` finding; Ruff is skipped and the syntax error is not an infrastructure failure. A failed admitted attempt should return a safe error body containing `request_id`; it must not expose its internal persisted attempt ID as `analysis_id`. A `request_id` identifies this HTTP request; an `analysis_id` identifies a successfully created/retrievable analysis. They are distinct values and purposes. The approved error object has exactly `code`, `message`, and `request_id`; do not include `details` or additional fields. Error messages must be fixed, safe, and server-generated, never copied from submitted data, credentials, exceptions, or provider responses.

```json
{
  "error": {
    "code": "invalid_request",
    "message": "The request is invalid.",
    "request_id": "req_..."
  }
}
```

| Scenario | Recommended response (proposed unless marked approved) |
| --- | --- |
| Malformed JSON / invalid JSON syntax | `400 invalid_request`; the admitted attempt was already counted and is persisted as failed |
| HTTP body above 12 MiB + 8 KiB, source above 2 MiB, or more than 50,000 lines | `413 request_too_large`; if authenticated and admitted, persist one failed attempt with safe metadata |
| Invalid request envelope, unsupported source kind/extension, or unsafe filename | `422 invalid_input`; admitted attempt is counted and failed metadata retained |
| Request quota already exceeded | `429 rate_limit_exceeded` (**approved status**); no additional counted attempt row |
| Another analysis is active for this user | `409 analysis_already_active`; count this under-quota request as an attempt and persist safe failure metadata |
| Valid Python text with syntax errors | `201 Created`; persist a completed analysis containing `PY-SYNTAX`; skip Ruff. This is a completed static-analysis result, not an infrastructure failure |
| AST worker timeout within static-analysis stage | `503 analysis_timeout`; persist safe failed-attempt metadata; never exceed the aggregate five-second analysis budget |
| Unexpected worker failure | `500 analysis_failed`; persist safe failed-attempt metadata; generic message only |
| Overall API operation reaches its separate 20-second deadline | `504 request_timeout`; persist safe failed-attempt metadata where the process can finalize it; no background continuation |
| Authentication failure | Recommend `401 unauthenticated`; no attempt is counted before authentication succeeds. Authentication protocol remains unresolved |
| Missing or another user's analysis | Recommend non-disclosing `404 not_found`; ownership-filtered query required |
| AI requested in Milestone 6, where AI is not enabled in this release | `201` static analysis result with no suggestions and `ai_assistance.status: "unavailable", code: "ai_not_enabled"`; no AI provider call |
| Gemini later unavailable/quota-limited/provider-failed | `201` static analysis result with `ai_assistance.status: "unavailable"`; exact reason codes remain for the Part 3 contract |

An active-analysis conflict is recorded directly as a `failed` attempt with `error_code="analysis_already_active"` and 24-hour retention. It does not create a second `processing` row, preserving the partial unique index on one processing analysis per owner. A quota decision and admitted attempt insert occur in one per-user serialized transaction; if accounting cannot be confirmed, return a fixed safe `503` and do not analyze the source.

Proposed examples for a persisted failed attempt and a quota rejection:

```json
{
  "error": {
    "code": "invalid_request",
    "message": "The request is invalid.",
    "request_id": "req_7b1d..."
  }
}
```

```json
{
  "error": {
    "code": "rate_limit_exceeded",
    "message": "The analysis request limit has been reached.",
    "request_id": "req_9c22..."
  }
}
```

These bodies intentionally omit `analysis_id`: failed-attempt row IDs are internal persistence identifiers, whereas `request_id` correlates the HTTP response. The error object has no `details` field, preventing arbitrary user-controlled or internal text from passing through this channel.

Never expose source, credentials, stack traces, worker details, or raw provider errors. Successful synchronous POST `201 Created`, quota-exceeded `429`, active-analysis conflict `409`, and the `201` syntax-error result are approved. Other listed status mappings/error codes remain recommendations requiring team review unless otherwise finalized above. Request quotas and attempt accounting were deferred during Milestone 6 and implemented in Milestone 9.

## History, ownership, and deletion

Every history/detail/delete operation requires authentication and must constrain the database query by the current user's ID. Deleting an analysis removes its findings and suggestions; the usage ledger is retained with `analysis_id` set to null. No project IDs or source excerpts are returned. Failed attempt rows are not listed as successful analyses.

**Approved history contract:** `GET /api/v1/analyses?limit=20&cursor=...` requires authentication. `limit` defaults to 20 and must be between 1 and 50. Pagination uses descending keyset order `(created_at, id)` and fetches `limit + 1` rows to determine whether another page exists. The opaque cursor is versioned Base64URL and contains only `created_at` and the analysis UUID. The cursor never supplies or changes the owner filter. A malformed or unsupported cursor returns `400 invalid_cursor` using the standard safe error envelope. Return only the authenticated owner's completed analyses whose retention has not expired; exclude processing and failed attempts. The response is `AnalysisHistoryResponse`:

```json
{
  "items": [
    {
      "analysis_id": "an_550e8400-e29b-41d4-a716-446655440000",
      "status": "completed",
      "filename": "example.py",
      "created_at": "2026-11-12T10:30:00Z",
      "completed_at": "2026-11-12T10:30:01Z",
      "finding_count": 1,
      "suggestion_count": 0,
      "ruff_status": "completed",
      "findings_truncated": false,
      "ai_status": "not_requested"
    }
  ],
  "next_cursor": null
}
```

History contains no source text, credentials, or source excerpts. Each item contains only the approved metadata fields shown above.

**Approved detail behavior:** `GET /api/v1/analyses/{analysis_id}` requires authentication and returns `200` with the same full `AnalysisResponse` shape as a successful POST, including findings and suggestions. It returns the same non-disclosing `404 analysis_not_found` for nonexistent, foreign-owned, expired, or otherwise ineligible analyses.

**Approved deletion behavior:** `DELETE /api/v1/analyses/{analysis_id}` requires authentication, an exact configured `Origin`, and a valid session-bound CSRF token in `X-CSRF-Token`. It deletes only an owner-owned completed analysis. Expired completed analyses remain deletable; processing analyses are ineligible. Missing, foreign-owned, and non-completed targets all receive the same non-disclosing `404 analysis_not_found`. Rejected Origins return `403 origin_not_allowed`; missing or invalid CSRF proofs return `403 csrf_invalid`. Success returns `204 No Content` with an empty body. Findings and suggestions are deleted through their existing cascades; the AI usage ledger remains with `analysis_id` set to null. Credentialed CORS permits DELETE only for configured frontend origins and permits the `X-CSRF-Token` header.

Completed results follow the approved 30-day retention period. Failed-attempt metadata follows the approved 24-hour retention period and is not successful history. Expired rows must not be exposed as retained history; cleanup behavior is a persistence/runtime responsibility.

## Approved authentication contract

All six team members approved Google OIDC Authorization Code Flow with PKCE S256, identity mapping by issuer plus subject, and server-side browser sessions. `GET /auth/login`, `GET /auth/callback`, `GET /auth/csrf`, and `POST /auth/logout` are implemented. The browser never receives Google access or ID tokens.

| Endpoint | Approved behavior |
| --- | --- |
| `GET /auth/login` | Create a persisted Google OIDC authorization transaction and redirect with HTTP `302` to Google's authorization endpoint using state, nonce, PKCE S256, and `openid email profile` scopes. Set the transaction-specific `__Host-oidc_txn_<id>` browser-binding cookie only after URL construction succeeds. The cookie is Secure, HttpOnly, SameSite=Lax, Path `/`, host-only, and expires with the 10-minute transaction. Provider or database failure returns HTTP `503` with the standard safe error envelope. |
| `GET /auth/callback` | Require exactly one valid state and the matching transaction-specific browser-binding cookie, then atomically consume the unexpired transaction before processing the authorization response. A Google authorization denial redirects to the fixed `{first_frontend_origin}/?auth=failed` destination without reflecting provider query values. Otherwise exchange the code and verify the ID token using the consumed transaction's PKCE verifier and nonce; resolve or create the user only by verified issuer plus subject; then issue a server-side session. Success redirects to `{first_frontend_origin}/`. Clear the transaction binding cookie after processing. Invalid, missing, expired, replayed, or mismatched transactions return HTTP `400`; exchange or ID-token verification failures return HTTP `502`; database failures return HTTP `503`. Error responses use only `error.code`, `error.message`, and `error.request_id` with fixed safe messages. Caller-provided redirect parameters are ignored. |
| `GET /auth/csrf` | Implemented. Require a valid session from the `__Host-pt_session` cookie and validate it without extending idle expiry. Return `200` with `{"csrf_token":"..."}` using the existing CSRF service. Match the `Origin` header exactly against the complete configured frontend-origin allowlist; missing, malformed, or unconfigured Origins return `403`. Missing, malformed, expired, or revoked sessions return `401`. Authentication/database runtime failures return `503` with a fixed safe message. Responses include `Cache-Control: no-store, private`, `Pragma: no-cache`, and `Vary: Cookie`. |
| `POST /auth/logout` | Implemented. Require an exact configured `Origin`, a valid `__Host-pt_session` cookie, and the session-bound CSRF token in `X-CSRF-Token`. Validate the session without extending idle expiry, verify the proof with the existing CSRF service, then revoke the session. Return `204` with no body and clear the session cookie using Secure, HttpOnly, SameSite=Lax, Path `/`, and no Domain. Missing, malformed, expired, or revoked sessions return `401` (`unauthenticated`) and clear the stale session cookie. Missing or invalid CSRF proof returns `403` (`csrf_invalid`) without clearing the cookie. Missing, malformed, or unconfigured Origin returns `403` (`origin_not_allowed`) without clearing the cookie. Database failures return `503` (`authentication_unavailable`). Errors use the standard safe envelope. If another request revokes the session after CSRF validation, logout still succeeds with `204` and clears the cookie. Credentialed CORS allows only configured frontend origins, GET/POST, and the `X-CSRF-Token` request header. |

The approved session token is 32 cryptographically random bytes; only its SHA-256 hash is stored. The implemented callback sets it in the `__Host-pt_session` cookie with Secure, HttpOnly, SameSite=Lax, host-only, and Path `/` attributes. The cookie expires at the session's 12-hour absolute lifetime; server-side session validation also enforces the approved 30-minute idle timeout. HMAC-derived CSRF tokens use a current key with previous-key overlap; if concurrent key rotation prevents safe validation/update, fail closed and require CSRF bootstrap/retry or reauthentication rather than accepting an unverifiable token. Same-origin deployment is preferred. No five-per-browser OIDC transaction limit applies; each transaction uses its own browser-binding cookie and expires after 10 minutes.

The OIDC callback uses the configured fixed redirect URI and fixed post-login destination derived from the first configured frontend origin. It does not accept caller-provided user IDs or return URLs. Identity lookup/provisioning uses only `(issuer, subject)`; email matching and account merging are prohibited. Authentication failures use fixed safe messages and do not reveal provider, database, token, or exception details. HTTP error responses use the standard `{"error":{"code":"...","message":"...","request_id":"..."}}` shape.

These choices do not approve GitHub authorization behavior. GitHub input remains disabled until its permission flow is decided. Authentication endpoint behavior above describes the current implementation; protected analysis/history routes have not been implemented.

## Versioning and deadlines

Use `/api/v1` for this API. The compatibility/deprecation window remains unresolved.

The five-second AST-plus-Ruff aggregate wall-clock limit is a requirement for the whole static-analysis stage, not five seconds per component. The 20-second full API-operation deadline is separate and must not relax the static-analysis limit. Implementation must share a monotonic deadline across AST and Ruff and safely stop/reap work at expiry; this is not implemented by this document.

### Browser profile preferences

Authenticated GET `/auth/profile-key` returns a stable per-account storage namespace in `key` and optional display claims in `google`. A missing profile returns an empty object. Only email verified by Google is displayed. It does not renew the idle timeout. The response is private and non-cacheable. This identifier grants no access. Manual profile fields are stored only in browser local storage. They remain readable on the device until cleared. They are unverified and never used for authentication.

### Optional hosted review

POST /api/v1/analyses/gemini requires the session cookie, allowed Origin, CSRF header and JSON fields analysis_id, source and consent (strict true). The ID must belong to the current user and still be available. Source is supplied again from the live editor. The server does not retain original code for comparison. This separate request does not alter the original static report.

Only files up to 6144 UTF-8 bytes within a 7400-byte prompt budget are eligible. The provider receives the file contents, extension, and up to ten rule IDs and line numbers. No file path, identity or cookies are included. The response includes explanation, example, corrected_code and check. An absent change yields an empty correction and null check. Otherwise check gives remaining finding count, truncation and incomplete flags and up to ten issues. No code is run. Preview the change before applying it. Use Recheck draft for a saved analysis.

Set PROOFTEST_GEMINI_ENABLED=true and GEMINI_API_KEY in the ignored project-root .env and restart the backend. Never use VITE_ for provider credentials. Use a dedicated key restricted to the Gemini API. Disable by setting the flag to false and restarting. Review provider terms before enabling. Free-tier data may be used for product improvement. Use only non-sensitive sample files. The credential filter is heuristic.

One provider request per saved analysis, 20 per owner per UTC day for linked records and 100 globally per UTC day. PostgreSQL serializes reservations. Each request reserves USD 0.01 against a USD 10 monthly application budget, including uncertain failures. This is a conservative accounting allowance, not a billing guarantee. Deletion detaches usage from an owner but retains the global reservation. Set provider-side limits too. Timeout 8 seconds, maximum 800 output tokens. Incomplete output is rejected. AI output is ephemeral.
