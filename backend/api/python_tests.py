"""Explicit, development-only test verification. No persistence or AI calls."""

import asyncio
import hashlib
import json
import os
import subprocess
import time
from collections import deque
from threading import Lock
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from backend.api.analyses import _analysis_uuid, _error_response
from backend.api.dependencies import (
    SESSION_COOKIE_NAME,
    AuthenticatedPrincipal,
    SessionActivityRoute,
    get_authenticated_principal,
    require_frontend_origin,
)
from backend.gemini import SECRET
from backend.persistence.analyses import AnalysisRepository
from backend.python_sandbox import LANGUAGES, run_case
from backend.sandbox_client import WorkerBudget, WorkerBusy, WorkerQuota, verify_remote

router = APIRouter(prefix="/api/v1/analyses", route_class=SessionActivityRoute)


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    stdin: str = Field(max_length=2000)
    expected: str = Field(max_length=2000)


class Verification(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    analysis_id: str = Field(max_length=50)
    draft: str = Field(min_length=1, max_length=32768)
    consent: Literal[True]
    enqueue: bool = False
    ticket: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")
    automated: bool = False
    cases: list[Case] = Field(min_length=1, max_length=5)


_gate = Lock()
_recent: deque[float] = deque()


def is_local(request: Request) -> bool:
    return bool(
        request.client
        and request.client.host in {"127.0.0.1", "::1"}
        and request.headers.get("origin") in {"http://localhost:5173", "http://127.0.0.1:5173"}
        and not any(h in request.headers for h in ("forwarded", "x-forwarded-for", "x-real-ip"))
    )


def verify(job: Verification, language="py"):
    if not _gate.acquire(blocking=False):
        return None
    try:
        now = time.monotonic()
        while _recent and _recent[0] <= now - 60:
            _recent.popleft()
        if len(_recent) + len(job.cases) > 15:
            return None
        _recent.extend([now] * len(job.cases))
        if language != "py":
            return [
                run_case(job.draft, c.stdin, c.expected, automated=job.automated, language=language)
                for c in job.cases
            ]
        if job.automated:
            return [
                run_case(job.draft, case.stdin, case.expected, automated=True) for case in job.cases
            ]
        return [run_case(job.draft, case.stdin, case.expected) for case in job.cases]
    finally:
        _gate.release()


@router.post("/sandbox-queue", include_in_schema=False)
async def queue_status(
    request: Request,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    _origin: None = Depends(require_frontend_origin),
):
    csrf = request.app.state.auth_runtime.csrf.verify(
        request.cookies.get(SESSION_COOKIE_NAME, ""), request.headers.get("x-csrf-token", "")
    )
    if not csrf.valid:
        return _error_response(403, "csrf_invalid", "CSRF validation failed.")
    try:
        raw = bytearray()
        async with asyncio.timeout(5):
            async for part in request.stream():
                if len(raw) + len(part) > 128:
                    raise ValueError
                raw.extend(part)
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("action") not in ("poll", "cancel"):
            raise ValueError
    except (ValueError, TimeoutError):
        return _error_response(422, "invalid_ticket", "Invalid queue request.")
    queue = request.app.state.worker_admission.queue
    result = queue.status(principal.user_id, data.get("ticket"), data["action"] == "cancel")
    if not result:
        return _error_response(404, "expired", "Queue ticket expired. Run the tests again.")
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.post("/code-tests", include_in_schema=False)
@router.post("/python-tests", include_in_schema=False)
async def python_tests(
    request: Request,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    _origin: None = Depends(require_frontend_origin),
):
    runtime = request.app.state.auth_runtime
    csrf = runtime.csrf.verify(
        request.cookies.get(SESSION_COOKIE_NAME, ""), request.headers.get("x-csrf-token", "")
    )
    if not csrf.valid:
        return _error_response(403, "csrf_invalid", "CSRF validation failed.")
    remote = os.environ.get("PROOFTEST_ISOLATED_WORKER") == "1"
    if os.environ.get("PROOFTEST_MODAL_DEV") == "1" and (
        not remote
        or not request.app.state.local_python
        or not is_local(request)
        or os.getenv("PROOFTEST_MODAL_BATCH") != "1"
    ):
        return _error_response(403, "disabled", "Development Modal worker is unavailable.")
    if remote and (
        not request.url.path.endswith("/code-tests")
        or os.environ.get("PROOFTEST_LOCAL_PYTHON") == "1"
    ):
        return _error_response(403, "disabled", "Conflicting execution configuration.")
    if not remote and (
        not request.app.state.local_python
        or os.environ.get("PROOFTEST_LOCAL_PYTHON") != "1"
        or not is_local(request)
    ):
        return _error_response(403, "disabled", "Code execution is disabled for this server.")
    try:
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            raise ValueError
        raw = bytearray()
        async with asyncio.timeout(10):
            async for chunk in request.stream():
                if len(raw) + len(chunk) > 98304:
                    raise ValueError
                raw.extend(chunk)
        body = json.loads(raw)
        if not isinstance(body, dict) or body.get("consent") is not True:
            raise ValueError
        job = Verification.model_validate(body)
        if remote and (SECRET.search(job.draft) or any(SECRET.search(c.stdin) for c in job.cases)):
            return _error_response(
                422,
                "sensitive_input",
                "Remove potential credentials from the draft and test input before sending them to a worker.",
            )
        aid = _analysis_uuid(job.analysis_id)
        if not aid or not job.draft.strip() or "\0" in job.draft or len(job.draft.encode()) > 32768:
            raise ValueError
    except TimeoutError:
        return _error_response(408, "request_timeout", "Test input timed out.")
    except (ValueError, RecursionError, UnicodeError):
        return _error_response(422, "invalid_test", "Check the draft, consent and test limits.")
    record = await asyncio.to_thread(
        AnalysisRepository(runtime.session_factory).get_completed, aid, principal.user_id
    )
    language = record.source_name.rsplit(".", 1)[-1].lower() if record else ""
    if language not in LANGUAGES or (
        request.url.path.endswith("/python-tests") and language != "py"
    ):
        return _error_response(404, "not_found", "Executable analysis not found.")
    try:
        if remote:
            queue = request.app.state.worker_admission.queue
            owner = principal.user_id
            if not queue.claim(owner, job.ticket):
                if job.ticket:
                    return _error_response(
                        409, "expired", "Queue ticket expired. Run the tests again."
                    )
                ticket = queue.join(owner) if job.enqueue else None
                if not ticket:
                    raise WorkerBusy
                return JSONResponse(
                    queue.status(owner, ticket),
                    status_code=202,
                    headers={"Cache-Control": "no-store"},
                )
            try:
                async with asyncio.timeout(650):
                    results = await verify_remote(job, language, owner, request)
            finally:
                queue.release()
        else:
            results = await asyncio.to_thread(verify, job, language)
    except WorkerBudget:
        return _error_response(
            429, "sandbox_budget", "Daily sandbox case limit reached. Try again later."
        )
    except (WorkerBusy, WorkerQuota) as exc:
        quota = isinstance(exc, WorkerQuota)
        response = _error_response(
            429,
            "sandbox_quota" if quota else "busy",
            "Sandbox quota reached. Retry in a minute."
            if quota
            else "Sandbox busy. Retry shortly.",
        )
        response.headers["Retry-After"] = "60" if quota else "5"
        return response
    except (OSError, RuntimeError, ValueError, RecursionError, subprocess.SubprocessError):
        return _error_response(
            503, "sandbox_unavailable", "Sandbox unavailable. No verified result."
        )
    if results is None:
        return _error_response(429, "busy", "Sandbox busy or at capacity. Retry in a minute.")
    return JSONResponse(
        {"results": results, "draft_sha256": hashlib.sha256(job.draft.encode()).hexdigest()},
        headers={"Cache-Control": "no-store"},
    )
