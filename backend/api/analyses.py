"""Authenticated synchronous static-analysis endpoint."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime
from threading import Lock
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.analysis_engine import (
    AnalysisInputError,
    AnalysisWorkerError,
    analyze_source,
)
from backend.api.dependencies import AuthenticatedPrincipal, get_authenticated_principal
from backend.api.schemas import (
    MAX_SOURCE_BYTES,
    MAX_SOURCE_LINES,
    AIAssistanceResponse,
    AnalysisRequest,
    AnalysisResponse,
    APIErrorResponse,
    FindingResponse,
)
from backend.persistence.analyses import (
    ActiveAnalysisExists,
    AnalysisClaimUnavailable,
    AnalysisOperationExpired,
    AnalysisRepository,
)
from backend.persistence.models import Analysis, Finding

ANALYSIS_PATH = "/api/v1/analyses"
MAX_REQUEST_BODY_BYTES = 320 * 1024
API_OPERATION_TIMEOUT_SECONDS = 20.0
router = APIRouter(prefix="/api/v1/analyses", tags=["analyses"])


class AnalysisFinalizationGate:
    """Atomically decide whether timeout may cancel work or must await finalization."""

    def __init__(self, deadline: float) -> None:
        self._deadline = deadline
        self._lock = Lock()
        self._finalization_entered = False
        self._claim_commit_in_progress = False
        self._expired = False

    def enter_finalization(self) -> bool:
        with self._lock:
            if self._expired or time.monotonic() >= self._deadline:
                self._expired = True
                return False
            self._finalization_entered = True
            return True

    def begin_claim_commit(self) -> None:
        with self._lock:
            if self._expired or time.monotonic() >= self._deadline:
                self._expired = True
                raise AnalysisOperationExpired
            self._claim_commit_in_progress = True

    def end_claim_commit(self) -> None:
        with self._lock:
            self._claim_commit_in_progress = False

    def expire_before_finalization(self) -> bool:
        """Return true if timeout won and request work can be cancelled."""
        with self._lock:
            if self._finalization_entered or self._claim_commit_in_progress:
                return False
            self._expired = True
            return True


def _error_response(status_code: int, code: str, message: str) -> JSONResponse:
    error = APIErrorResponse(
        error={"code": code, "message": message, "request_id": f"req_{uuid4()}"}
    )
    return JSONResponse(status_code=status_code, content=error.model_dump(mode="json"))


class AnalysisBodyLimitMiddleware:
    """Bound and replay analysis request bodies before any JSON parsing occurs."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope.get("method") != "POST"
            or scope.get("path") != ANALYSIS_PATH
        ):
            await self.app(scope, receive, send)
            return

        started_at = time.monotonic()
        deadline = started_at + API_OPERATION_TIMEOUT_SECONDS
        scope.setdefault("state", {})["analysis_started_at"] = started_at
        scope["state"]["analysis_deadline"] = deadline
        finalization_gate = AnalysisFinalizationGate(deadline)
        scope["state"]["analysis_finalization_gate"] = finalization_gate
        response_started = False
        timed_out = False

        async def tracked_send(message: Message) -> None:
            nonlocal response_started
            if timed_out:
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        content_length = headers.get(b"content-length")
        if content_length is not None:
            try:
                if int(content_length) > MAX_REQUEST_BODY_BYTES:
                    await self._too_large(scope, receive, tracked_send)
                    return
            except ValueError:
                # Do not trust malformed length metadata; enforce the streamed byte cap.
                pass

        chunks: list[bytes] = []
        total = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                await self._unavailable(scope, receive, send)
                return
            try:
                message = await asyncio.wait_for(receive(), timeout=remaining)
            except TimeoutError:
                await self._unavailable(scope, receive, send)
                return
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            total += len(chunk)
            if total > MAX_REQUEST_BODY_BYTES:
                await self._too_large(scope, receive, tracked_send)
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break

        body = b"".join(chunks)
        replayed = False

        async def replay_receive() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            await self._unavailable(scope, receive, send)
            return
        app_task = asyncio.get_running_loop().create_task(
            self.app(scope, replay_receive, tracked_send)
        )
        done, _pending = await asyncio.wait({app_task}, timeout=remaining)
        if app_task not in done:
            if not finalization_gate.expire_before_finalization():
                # A transaction has entered finalization. Wait for its confirmed outcome;
                # returning a timeout response while its thread commits would be ambiguous.
                await app_task
                return
            timed_out = True
            app_task.cancel()
            app_task.add_done_callback(self._consume_task)
            if not response_started:
                await self._unavailable(scope, receive, send)
            return
        await app_task

    async def _too_large(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = _error_response(
            413, "request_too_large", "The request exceeds the allowed size."
        )
        await response(scope, receive, send)

    async def _unavailable(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = _error_response(
            503, "analysis_unavailable", "Analysis is temporarily unavailable."
        )
        await response(scope, receive, send)

    @staticmethod
    def _consume_task(task: asyncio.Task[None]) -> None:
        """Retrieve an abandoned request task's exception after the response deadline."""
        try:
            task.exception()
        except asyncio.CancelledError:
            pass


@router.post("", response_model=AnalysisResponse, status_code=201)
async def create_analysis(
    request: Request,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
) -> AnalysisResponse | JSONResponse:
    """Validate, analyze, and atomically persist one owner's static-analysis result."""
    deadline = getattr(
        request.state,
        "analysis_deadline",
        time.monotonic() + API_OPERATION_TIMEOUT_SECONDS,
    )
    claim: Analysis | None = None
    claim_id: UUID | None = None
    repository = AnalysisRepository(request.app.state.auth_runtime.session_factory)
    finalization_gate: AnalysisFinalizationGate = getattr(
        request.state,
        "analysis_finalization_gate",
        AnalysisFinalizationGate(deadline),
    )

    try:
        if time.monotonic() >= deadline:
            return _error_response(
                503, "analysis_unavailable", "Analysis is temporarily unavailable."
            )
        if (
            request.headers.get("content-type", "").split(";", 1)[0].strip().casefold()
            != "application/json"
        ):
            return _error_response(422, "invalid_input", "The request is invalid.")
        try:
            payload: Any = json.loads(await request.body())
        except (json.JSONDecodeError, UnicodeDecodeError):
            return _error_response(400, "invalid_request", "The request is invalid.")
        source_payload = payload.get("source") if isinstance(payload, dict) else None
        raw_source = source_payload.get("source_text") if isinstance(source_payload, dict) else None
        if isinstance(raw_source, str):
            try:
                source_size = len(raw_source.encode("utf-8"))
            except UnicodeEncodeError:
                source_size = 0
            if source_size > MAX_SOURCE_BYTES or len(raw_source.splitlines()) > MAX_SOURCE_LINES:
                return _error_response(
                    413, "request_too_large", "The request exceeds the allowed size."
                )
        try:
            analysis_request = AnalysisRequest.model_validate(payload)
        except ValidationError:
            return _error_response(422, "invalid_input", "The request is invalid.")

        if time.monotonic() >= deadline:
            return _error_response(
                503, "analysis_unavailable", "Analysis is temporarily unavailable."
            )
        claim_id = uuid4()
        claim = await asyncio.to_thread(
            repository.create_claim,
            principal.user_id,
            analysis_request.include_ai_explanation,
            deadline,
            analysis_id=claim_id,
            before_commit=finalization_gate.begin_claim_commit,
            after_commit=finalization_gate.end_claim_commit,
        )
        if time.monotonic() >= deadline:
            await asyncio.to_thread(repository.remove_claim, claim.id, principal.user_id)
            claim = None
            claim_id = None
            return _error_response(
                503, "analysis_unavailable", "Analysis is temporarily unavailable."
            )

        result = await asyncio.to_thread(
            analyze_source,
            analysis_request.source.source_text,
            analysis_request.source.filename,
        )
        if time.monotonic() >= deadline:
            await asyncio.to_thread(repository.remove_claim, claim.id, principal.user_id)
            claim = None
            claim_id = None
            return _error_response(
                503, "analysis_unavailable", "Analysis is temporarily unavailable."
            )

        if not finalization_gate.enter_finalization():
            await asyncio.to_thread(repository.remove_claim, claim.id, principal.user_id)
            claim = None
            claim_id = None
            return _error_response(
                503, "analysis_unavailable", "Analysis is temporarily unavailable."
            )

        def build_response(analysis: Analysis, finding_records: list[Finding]) -> AnalysisResponse:
            findings = [
                FindingResponse(
                    finding_id=f"fd_{record.id}",
                    category="static_analysis",
                    rule_id=finding.rule_id,
                    origin=finding.origin,
                    title=finding.title,
                    message=finding.description,
                    severity=finding.severity,
                    file_path=analysis_request.source.filename,
                    line_start=finding.line_number,
                    line_end=finding.line_number,
                    column_start=finding.column_number,
                    source_location=finding.source_location,
                )
                for finding, record in zip(result.findings, finding_records, strict=True)
            ]
            return AnalysisResponse(
                request_id=f"req_{uuid4()}",
                analysis_id=f"an_{analysis.id}",
                status="completed",
                created_at=_utc_timestamp(analysis.created_at),
                completed_at=_utc_timestamp(analysis.finished_at),
                filename=analysis_request.source.filename,
                ruff_status=result.ruff_status.value,
                ruff_message=result.ruff_message,
                findings_truncated=result.findings_truncated,
                findings=findings,
                suggestions=[],
                ai_assistance=AIAssistanceResponse(
                    status="unavailable"
                    if analysis_request.include_ai_explanation
                    else "not_requested",
                    code="ai_not_enabled" if analysis_request.include_ai_explanation else None,
                ),
            )

        response = await asyncio.to_thread(
            repository.complete_claim,
            analysis_id=claim.id,
            owner_user_id=principal.user_id,
            source_name=analysis_request.source.filename,
            result=result,
            response_builder=build_response,
        )
        claim = None
        claim_id = None
        return response
    except ActiveAnalysisExists:
        return _error_response(
            409, "analysis_already_active", "An analysis is already in progress."
        )
    except AnalysisInputError:
        return _error_response(422, "invalid_input", "The request is invalid.")
    # A lost connection during COMMIT can leave its outcome unknown to this process.
    # The response stays generic; callers may need to retry/reconcile if the DB committed.
    except (
        AnalysisWorkerError,
        AnalysisClaimUnavailable,
        AnalysisOperationExpired,
        SQLAlchemyError,
    ):
        return _error_response(503, "analysis_unavailable", "Analysis is temporarily unavailable.")
    except Exception:
        return _error_response(503, "analysis_unavailable", "Analysis is temporarily unavailable.")
    finally:
        if claim is not None or claim_id is not None:
            try:
                await asyncio.to_thread(
                    repository.remove_claim,
                    claim.id if claim is not None else claim_id,
                    principal.user_id,
                )
            except SQLAlchemyError:
                # The lease remains as the bounded recovery path if storage is unavailable.
                pass


def _utc_timestamp(value: datetime | None) -> datetime:
    """Normalize SQLite's naive UTC datetimes for the strict public response schema."""
    if value is None:
        raise AnalysisClaimUnavailable
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value
