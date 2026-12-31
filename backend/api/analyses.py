"""Authenticated synchronous static-analysis endpoint."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import UTC, datetime
from threading import Lock
from typing import Any, Literal
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend import gemini
from backend.analysis_engine import (
    AnalysisInputError,
    AnalysisWorkerError,
    analyze_source,
)
from backend.api.dependencies import (
    SESSION_COOKIE_NAME,
    AuthenticatedPrincipal,
    SessionActivityRoute,
    get_authenticated_principal,
    require_frontend_origin,
)
from backend.api.schemas import (
    MAX_SOURCE_BYTES,
    MAX_SOURCE_LINES,
    AIAssistanceResponse,
    AnalysisHistoryItem,
    AnalysisHistoryResponse,
    AnalysisRequest,
    AnalysisResponse,
    AnalysisSourceRequest,
    APIErrorResponse,
    FindingResponse,
    SuggestionResponse,
)
from backend.persistence.analyses import (
    ActiveAnalysisExists,
    AnalysisClaimUnavailable,
    AnalysisOperationExpired,
    AnalysisQuotaExceeded,
    AnalysisRepository,
    InvalidAnalysisCursor,
)
from backend.persistence.models import Analysis, Finding

ANALYSIS_PATH = "/api/v1/analyses"
MAX_REQUEST_BODY_BYTES = 12 * 1024 * 1024 + 8192
API_OPERATION_TIMEOUT_SECONDS = 20.0
router = APIRouter(prefix="/api/v1/analyses", tags=["analyses"], route_class=SessionActivityRoute)
logger = logging.getLogger(__name__)

DiagnosticStage = Literal[
    "api_operation_deadline",
    "csrf_verification",
    "analysis_admission",
    "analysis_preparation",
    "analysis_execution",
    "analysis_persistence",
    "failed_attempt_finalization",
]

_VALIDATION_MODEL_NAMES = frozenset(
    {
        "AnalysisRequest",
        "AnalysisSourceRequest",
        "FindingResponse",
        "SuggestionResponse",
        "AIAssistanceResponse",
        "AnalysisResponse",
    }
)
_VALIDATION_FIELD_NAMES = frozenset(
    {
        "kind",
        "filename",
        "source_text",
        "source",
        "include_ai_explanation",
        "finding_id",
        "category",
        "rule_id",
        "origin",
        "title",
        "message",
        "severity",
        "file_path",
        "line_start",
        "line_end",
        "column_start",
        "source_location",
        "request_id",
        "analysis_id",
        "status",
        "created_at",
        "completed_at",
        "ruff_status",
        "ruff_message",
        "findings_truncated",
        "findings",
        "suggestions",
        "suggestion_id",
        "text",
        "advisory",
        "model_identifier",
        "ai_assistance",
        "code",
    }
)
_VALIDATION_ERROR_TYPES = frozenset(
    {
        "greater_than",
        "literal_error",
        "missing",
        "string_too_long",
        "string_too_short",
        "too_long",
        "type_error",
        "value_error",
    }
)


def _diagnose_503(
    stage: DiagnosticStage, exception_class: str, request_id: str | None = None
) -> None:
    """Emit only fixed diagnostic metadata; never include exception details."""
    logger.warning(
        "analysis_503 event=analysis_unavailable request_id=%s exception_class=%s stage=%s",
        request_id or "unavailable",
        exception_class,
        stage,
    )


def _diagnose_validation_error(error: ValidationError, request_id: str | None) -> None:
    """Log only allowlisted Pydantic metadata, excluding inputs, context, and messages."""
    model_name = error.title if error.title in _VALIDATION_MODEL_NAMES else "UnknownModel"
    for detail in error.errors(include_url=False, include_context=False, include_input=False):
        location_parts: list[str] = []
        for part in detail["loc"]:
            if type(part) is int and part >= 0:
                location_parts.append(str(part))
            elif isinstance(part, str) and part in _VALIDATION_FIELD_NAMES:
                location_parts.append(part)
            else:
                location_parts.append("unknown")
        location = ".".join(location_parts) if location_parts else "$model"
        error_type = detail["type"] if detail["type"] in _VALIDATION_ERROR_TYPES else "other"
        logger.warning(
            "analysis_validation_failure event=analysis_validation_failure "
            "request_id=%s model_class=%s loc=%s validation_error_type=%s "
            "stage=analysis_persistence",
            request_id or "unavailable",
            model_name,
            location,
            error_type,
        )


class RequestBodyTooLarge(Exception):
    """The bounded ASGI request reader observed bytes beyond the approved cap."""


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


def _error_response(
    status_code: int, code: str, message: str, *, request_id: str | None = None
) -> JSONResponse:
    error = APIErrorResponse(
        error={"code": code, "message": message, "request_id": request_id or f"req_{uuid4()}"}
    )
    return JSONResponse(status_code=status_code, content=error.model_dump(mode="json"))


class AnalysisBodyLimitMiddleware:
    """Bound request bytes as the route reads them and enforce the operation deadline."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope.get("method") != "POST"
            or scope.get("path") not in (ANALYSIS_PATH, ANALYSIS_PATH + "/gemini")
        ):
            await self.app(scope, receive, send)
            return

        started_at = time.monotonic()
        budget = (
            gemini.PROVIDER_TIMEOUT + 15
            if scope["path"] == ANALYSIS_PATH + "/gemini"
            else API_OPERATION_TIMEOUT_SECONDS
        )
        deadline = started_at + budget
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
        declared_too_large = False
        if content_length is not None:
            try:
                declared_too_large = int(content_length) > MAX_REQUEST_BODY_BYTES
            except ValueError:
                # Do not trust malformed length metadata; enforce the streamed byte cap.
                pass
        total = 0

        async def limited_receive() -> Message:
            nonlocal total
            if declared_too_large:
                raise RequestBodyTooLarge
            message = await receive()
            if message["type"] == "http.request":
                total += len(message.get("body", b""))
                if total > MAX_REQUEST_BODY_BYTES:
                    raise RequestBodyTooLarge
            return message

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            await self._unavailable(scope, receive, send)
            return
        app_task = asyncio.get_running_loop().create_task(
            self.app(scope, limited_receive, tracked_send)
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

    async def _unavailable(self, scope: Scope, receive: Receive, send: Send) -> None:
        request_id = f"req_{uuid4()}"
        _diagnose_503("api_operation_deadline", "TimeoutError", request_id)
        response = _error_response(
            503,
            "analysis_unavailable",
            "Analysis is temporarily unavailable.",
            request_id=request_id,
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
    _origin: None = Depends(require_frontend_origin),
) -> AnalysisResponse | JSONResponse:
    """Verify browser request security before admitting or counting the analysis."""
    raw_session_token = request.cookies.get(SESSION_COOKIE_NAME, "")
    csrf_token = request.headers.get("x-csrf-token", "")
    try:
        verification = request.app.state.auth_runtime.csrf.verify(raw_session_token, csrf_token)
    except Exception as error:
        request_id = f"req_{uuid4()}"
        _diagnose_503("csrf_verification", type(error).__name__, request_id)
        return _error_response(
            503,
            "analysis_unavailable",
            "Analysis is temporarily unavailable.",
            request_id=request_id,
        )
    if not verification.valid:
        return _error_response(403, "csrf_invalid", "CSRF validation failed.")

    deadline = getattr(
        request.state,
        "analysis_deadline",
        time.monotonic() + API_OPERATION_TIMEOUT_SECONDS,
    )
    repository = AnalysisRepository(request.app.state.auth_runtime.session_factory)
    attempt_id = uuid4()
    admission_started = False
    attempt_confirmed = False
    attempt_finalized = False
    analysis_completed = False
    source_name: str | None = None
    failure_code = "analysis_unavailable"
    current_stage: DiagnosticStage = "analysis_admission"
    finalization_gate: AnalysisFinalizationGate = getattr(
        request.state,
        "analysis_finalization_gate",
        AnalysisFinalizationGate(deadline),
    )

    async def failed_response(
        status_code: int,
        code: str,
        message: str,
        *,
        diagnostic_stage: DiagnosticStage = "api_operation_deadline",
        diagnostic_exception_class: str = "TimeoutError",
        validation_error: ValidationError | None = None,
    ) -> JSONResponse:
        nonlocal attempt_finalized, failure_code
        failure_code = code
        request_id = f"req_{uuid4()}" if status_code == 503 else None
        if status_code == 503:
            _diagnose_503(diagnostic_stage, diagnostic_exception_class, request_id)
            if validation_error is not None:
                _diagnose_validation_error(validation_error, request_id)
        if attempt_confirmed and not attempt_finalized:
            try:
                await asyncio.to_thread(
                    repository.finalize_failed_attempt,
                    attempt_id,
                    principal.user_id,
                    code,
                    source_name=source_name,
                )
                attempt_finalized = True
            except Exception as error:
                request_id = request_id or f"req_{uuid4()}"
                _diagnose_503("failed_attempt_finalization", type(error).__name__, request_id)
                return _error_response(
                    503,
                    "analysis_unavailable",
                    "Analysis is temporarily unavailable.",
                    request_id=request_id,
                )
        return _error_response(status_code, code, message, request_id=request_id)

    try:
        admission_started = True
        admission = await asyncio.to_thread(
            repository.admit_attempt,
            principal.user_id,
            deadline,
            analysis_id=attempt_id,
            before_commit=finalization_gate.begin_claim_commit,
            after_commit=finalization_gate.end_claim_commit,
        )
        attempt_confirmed = True
        if admission.active_conflict:
            attempt_finalized = True
            return _error_response(
                409, "analysis_already_active", "An analysis is already in progress."
            )

        if time.monotonic() >= deadline:
            return await failed_response(
                503,
                "analysis_unavailable",
                "Analysis is temporarily unavailable.",
                diagnostic_stage=current_stage,
            )
        if (
            request.headers.get("content-type", "").split(";", 1)[0].strip().casefold()
            != "application/json"
        ):
            return await failed_response(422, "invalid_input", "The request is invalid.")
        try:
            payload: Any = json.loads(await request.body())
        except RequestBodyTooLarge:
            return await failed_response(
                413, "request_too_large", "The request exceeds the allowed size."
            )
        except (json.JSONDecodeError, UnicodeDecodeError):
            return await failed_response(400, "invalid_request", "The request is invalid.")
        source_payload = payload.get("source") if isinstance(payload, dict) else None
        raw_source = source_payload.get("source_text") if isinstance(source_payload, dict) else None
        if isinstance(raw_source, str):
            try:
                source_size = len(raw_source.encode("utf-8"))
            except UnicodeEncodeError:
                source_size = 0
            if source_size > MAX_SOURCE_BYTES or len(raw_source.splitlines()) > MAX_SOURCE_LINES:
                return await failed_response(
                    413, "request_too_large", "The request exceeds the allowed size."
                )
        try:
            analysis_request = AnalysisRequest.model_validate(payload)
        except ValidationError:
            return await failed_response(422, "invalid_input", "The request is invalid.")

        current_stage = "analysis_preparation"
        if time.monotonic() >= deadline:
            return await failed_response(
                503,
                "analysis_unavailable",
                "Analysis is temporarily unavailable.",
                diagnostic_stage=current_stage,
            )
        source_name = analysis_request.source.filename
        if not await asyncio.to_thread(
            repository.prepare_attempt,
            attempt_id,
            principal.user_id,
            source_name=source_name,
            include_ai_explanation=analysis_request.include_ai_explanation,
        ):
            raise AnalysisClaimUnavailable
        if time.monotonic() >= deadline:
            return await failed_response(
                503,
                "analysis_unavailable",
                "Analysis is temporarily unavailable.",
                diagnostic_stage=current_stage,
            )

        current_stage = "analysis_execution"
        result = await asyncio.to_thread(
            analyze_source,
            analysis_request.source.source_text,
            analysis_request.source.filename,
        )
        if time.monotonic() >= deadline:
            return await failed_response(
                503,
                "analysis_unavailable",
                "Analysis is temporarily unavailable.",
                diagnostic_stage=current_stage,
            )
        if not finalization_gate.enter_finalization():
            return await failed_response(
                503,
                "analysis_unavailable",
                "Analysis is temporarily unavailable.",
                diagnostic_stage="analysis_persistence",
            )

        current_stage = "analysis_persistence"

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
                completed_at=_utc_timestamp(analysis.completed_at),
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
            analysis_id=attempt_id,
            owner_user_id=principal.user_id,
            source_name=analysis_request.source.filename,
            result=result,
            response_builder=build_response,
        )
        analysis_completed = True
        attempt_finalized = True
        return response
    except AnalysisQuotaExceeded:
        # A quota rejection commits stale-claim recovery only and creates no row for
        # this rejected request.
        attempt_id = None
        return _error_response(
            429, "rate_limit_exceeded", "The analysis request limit has been reached."
        )
    except ActiveAnalysisExists:
        return await failed_response(
            409, "analysis_already_active", "An analysis is already in progress."
        )
    except AnalysisInputError:
        return await failed_response(422, "invalid_input", "The request is invalid.")
    except ValidationError as error:
        return await failed_response(
            503,
            "analysis_unavailable",
            "Analysis is temporarily unavailable.",
            diagnostic_stage="analysis_persistence",
            diagnostic_exception_class=type(error).__name__,
            validation_error=error,
        )
    # A lost connection during COMMIT can leave its outcome unknown to this process.
    # The response stays generic; callers may need to retry/reconcile if the DB committed.
    except (
        AnalysisWorkerError,
        AnalysisClaimUnavailable,
        AnalysisOperationExpired,
        SQLAlchemyError,
    ) as error:
        return await failed_response(
            503,
            "analysis_unavailable",
            "Analysis is temporarily unavailable.",
            diagnostic_stage=current_stage,
            diagnostic_exception_class=type(error).__name__,
        )
    except Exception as error:
        return await failed_response(
            503,
            "analysis_unavailable",
            "Analysis is temporarily unavailable.",
            diagnostic_stage="analysis_persistence",
            diagnostic_exception_class=type(error).__name__,
        )
    finally:
        if admission_started and not analysis_completed and not attempt_finalized and attempt_id:
            try:
                await asyncio.to_thread(
                    repository.finalize_failed_attempt,
                    attempt_id,
                    principal.user_id,
                    failure_code,
                    source_name=source_name,
                )
            except Exception as error:
                # The 20-second lease remains the bounded recovery path if storage fails.
                _diagnose_503("failed_attempt_finalization", type(error).__name__)


def _utc_timestamp(value: datetime | None) -> datetime:
    """Normalize database timestamps to UTC for the strict public response schema."""
    if value is None:
        raise AnalysisClaimUnavailable
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _analysis_uuid(value: str) -> UUID | None:
    """Parse the public analysis identifier without exposing validation details."""
    identifier = value.removeprefix("an_")
    try:
        return UUID(identifier)
    except (ValueError, AttributeError):
        return None


@router.get("", response_model=AnalysisHistoryResponse)
def list_analyses(
    request: Request,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
) -> AnalysisHistoryResponse | JSONResponse:
    """Return one authenticated owner's retained completed analyses."""
    limit_values = request.query_params.getlist("limit")
    cursor_values = request.query_params.getlist("cursor")
    if len(limit_values) > 1 or len(cursor_values) > 1:
        return _error_response(422, "invalid_input", "The request is invalid.")
    try:
        limit = int(limit_values[0]) if limit_values else 20
        if not 1 <= limit <= 50:
            return _error_response(422, "invalid_input", "The request is invalid.")
    except ValueError:
        return _error_response(422, "invalid_input", "The request is invalid.")

    repository = AnalysisRepository(request.app.state.auth_runtime.session_factory)
    try:
        records, next_cursor = repository.list_completed(
            principal.user_id, limit, cursor_values[0] if cursor_values else None
        )
        items = [
            AnalysisHistoryItem(
                analysis_id=f"an_{record.analysis.id}",
                status="completed",
                filename=record.analysis.source_name or "",
                created_at=_utc_timestamp(record.analysis.created_at),
                completed_at=_utc_timestamp(record.analysis.completed_at),
                finding_count=record.finding_count,
                suggestion_count=record.suggestion_count,
                ruff_status=record.analysis.ruff_status,
                findings_truncated=record.analysis.findings_truncated,
                ai_status=record.analysis.ai_status,
            )
            for record in records
        ]
        return AnalysisHistoryResponse(items=items, next_cursor=next_cursor)
    except InvalidAnalysisCursor:
        return _error_response(400, "invalid_cursor", "The history cursor is invalid.")
    except Exception:
        return _error_response(503, "analysis_unavailable", "Analysis is temporarily unavailable.")


@router.get("/{analysis_id}", response_model=AnalysisResponse)
def get_analysis(
    analysis_id: str,
    request: Request,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
) -> AnalysisResponse | JSONResponse:
    """Return one retained analysis only when it belongs to the authenticated owner."""
    parsed_id = _analysis_uuid(analysis_id)
    if parsed_id is None:
        return _error_response(404, "analysis_not_found", "The analysis was not found.")
    repository = AnalysisRepository(request.app.state.auth_runtime.session_factory)
    try:
        analysis = repository.get_completed(parsed_id, principal.user_id)
        if analysis is None:
            return _error_response(404, "analysis_not_found", "The analysis was not found.")
        filename = analysis.source_name or ""
        findings = [
            FindingResponse(
                finding_id=f"fd_{finding.id}",
                category="static_analysis",
                rule_id=finding.rule_id,
                origin=finding.origin,
                title=finding.title,
                message=finding.description,
                severity=finding.severity,
                file_path=filename,
                line_start=finding.line_number,
                line_end=finding.line_number,
                column_start=finding.column_number,
                source_location=f"{filename}:{finding.line_number}:{finding.column_number}",
            )
            for finding in analysis.findings
        ]
        suggestions = [
            SuggestionResponse(
                suggestion_id=f"sg_{suggestion.id}",
                text=suggestion.text,
                advisory=True,
                model_identifier=suggestion.model_identifier,
            )
            for suggestion in analysis.suggestions
        ]
        return AnalysisResponse(
            request_id=f"req_{uuid4()}",
            analysis_id=f"an_{analysis.id}",
            status="completed",
            created_at=_utc_timestamp(analysis.created_at),
            completed_at=_utc_timestamp(analysis.completed_at),
            filename=filename,
            ruff_status=analysis.ruff_status,
            ruff_message=analysis.ruff_message,
            findings_truncated=analysis.findings_truncated,
            findings=findings,
            suggestions=suggestions,
            ai_assistance=AIAssistanceResponse(
                status=analysis.ai_status,
                code=analysis.ai_code,
            ),
        )
    except Exception:
        return _error_response(503, "analysis_unavailable", "Analysis is temporarily unavailable.")


@router.delete("/{analysis_id}", status_code=204)
def delete_analysis(
    analysis_id: str,
    request: Request,
    _origin: None = Depends(require_frontend_origin),
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
) -> Response:
    """Verify browser origin and CSRF proof before deleting an owner's completed analysis."""
    parsed_id = _analysis_uuid(analysis_id)
    if parsed_id is None:
        return _error_response(404, "analysis_not_found", "The analysis was not found.")
    raw_session_token = request.cookies.get(SESSION_COOKIE_NAME, "")
    csrf_token = request.headers.get("x-csrf-token", "")
    try:
        verification = request.app.state.auth_runtime.csrf.verify(raw_session_token, csrf_token)
    except Exception:
        return _error_response(503, "analysis_unavailable", "Analysis is temporarily unavailable.")
    if not verification.valid:
        return _error_response(403, "csrf_invalid", "CSRF validation failed.")
    repository = AnalysisRepository(request.app.state.auth_runtime.session_factory)
    try:
        if not repository.delete_completed(parsed_id, principal.user_id):
            return _error_response(404, "analysis_not_found", "The analysis was not found.")
        return Response(status_code=204)
    except Exception:
        return _error_response(503, "analysis_unavailable", "Analysis is temporarily unavailable.")


@router.post("/gemini")
async def gemini_review(
    request: Request,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    _origin: None = Depends(require_frontend_origin),
) -> JSONResponse:
    runtime = request.app.state.auth_runtime
    try:
        verification = runtime.csrf.verify(
            request.cookies.get(SESSION_COOKIE_NAME, ""), request.headers.get("x-csrf-token", "")
        )
        if not verification.valid:
            return _error_response(403, "csrf_invalid", "CSRF validation failed.")
        key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not key or os.environ.get("PROOFTEST_GEMINI_ENABLED") != "true":
            return _error_response(503, "ai_disabled", "Gemini is disabled on this server.")
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            raise ValueError
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 49152:
                raise ValueError
        data = json.loads(body)
        if (
            not isinstance(data, dict)
            or data.get("consent") is not True
            or not isinstance(data.get("analysis_id"), str)
        ):
            raise ValueError
        if "requirements" in data and data.get("share_requirements") is not True:
            raise ValueError
        aid = _analysis_uuid(data["analysis_id"])
        if not aid:
            raise ValueError
        record = await asyncio.to_thread(
            AnalysisRepository(runtime.session_factory).get_completed, aid, principal.user_id
        )
        if not record:
            return _error_response(404, "analysis_not_found", "The analysis was not found.")
        source = AnalysisSourceRequest(
            kind="text", filename=record.source_name, source_text=data.get("source")
        )
        if len(source.source_text.encode()) > 6144:
            raise ValueError
        message = gemini.prompt(
            source.source_text,
            source.filename.rsplit(".", 1)[1],
            record.findings,
            data.get("requirements", ""),
            repair=data.get("repair") is True,
        )
    except (ValueError, RecursionError, UnicodeError):
        return _error_response(
            422,
            "ai_input",
            "Confirm consent, remove secrets and limit source to 6 KiB and requirements to 2,000 bytes / 20 lines.",
        )
    except SQLAlchemyError:
        return _error_response(503, "ai_unavailable", "Review unavailable.")
    try:
        uid = await asyncio.to_thread(
            gemini.reserve, runtime.session_factory, aid, principal.user_id
        )
        if uid is None:
            return _error_response(
                429,
                "ai_limit",
                "This review was already requested or the AI limit was reached. Failed attempts count. A retry requires a new analysis and available quota.",
            )
        usage = None
        try:
            review, usage = await gemini.generate(key, message)
        finally:
            await asyncio.to_thread(gemini.finish, runtime.session_factory, uid, usage)
        code = review.corrected_code
        example = review.example
        # Only restore escaped breaks if the entire file otherwise matches
        # a single known strict equality edit. Preserve escapes in strings.
        original = source.source_text.replace("\r\n", "\n")
        if source.filename.endswith((".js", ".ts")) and "\n" in original:
            for op in (" == ", " != "):
                expected = original.replace(op, op.rstrip() + "= ", 1)
                if expected != original and code.strip() in {
                    expected.strip().replace("\n", ""),
                    expected.strip().replace("\n", r"\n"),
                    expected.replace("\n", r"\n"),
                }:
                    code = expected
                if expected != original and code.strip() == expected.strip():
                    # Use exact lines so the model cannot add stray punctuation.
                    for before, after in zip(original.splitlines(), expected.splitlines()):
                        if before != after and len(before) <= 180:
                            example = f"Before: {before.strip()}\nAfter: {after.strip()}"
                            break
                    break
        check = None
        if code.strip() and code.strip() != source.source_text.strip():
            corrected = AnalysisSourceRequest(
                kind="text", filename=source.filename, source_text=code
            )
            result = await asyncio.to_thread(
                analyze_source, corrected.source_text, corrected.filename
            )
            check = {
                "remaining": len(result.findings),
                "truncated": result.findings_truncated,
                "incomplete": source.filename.endswith(".py")
                and result.ruff_status.value != "completed",
                "issues": [{"line": f.line_number, "title": f.title} for f in result.findings[:10]],
            }
        else:
            code = ""
        return JSONResponse(
            {
                "explanation": review.explanation,
                "example": example,
                "corrected_code": code,
                "check": check,
            },
            headers={"Cache-Control": "private, no-store"},
        )
    except gemini.ProviderBusy:
        return _error_response(
            429,
            "ai_capacity",
            "Gemini is at capacity. Your findings are saved. Try a new analysis later.",
        )
    except (TimeoutError, httpx.TimeoutException):
        return _error_response(
            503,
            "ai_timeout",
            "Gemini timed out. Static findings are saved. Start a new analysis to request another review.",
        )
    except Exception:
        return _error_response(
            503,
            "ai_unavailable",
            "Gemini review unavailable. Your static findings are saved. Try a new analysis later to request another review.",
        )
