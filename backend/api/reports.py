"""Authenticated on-demand analysis report downloads."""

from __future__ import annotations

from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from backend.api.dependencies import (
    AuthenticatedPrincipal,
    SessionActivityRoute,
    get_authenticated_principal,
)
from backend.api.schemas import APIErrorResponse
from backend.persistence.analyses import AnalysisRepository
from backend.reports.export_schema import build_analysis_report
from backend.reports.html_export import serialize_html_report
from backend.reports.json_export import (
    ReportTooLarge,
    serialize_json_report,
    serialize_json_value,
)
from backend.reports.pdf_export import generate_pdf_report
from backend.reports.sarif_export import build_sarif_report

router = APIRouter(
    prefix="/api/v1/analyses", tags=["analysis-reports"], route_class=SessionActivityRoute
)
MAX_REPORT_BYTES = 5 * 1024 * 1024


def _error_response(status_code: int, code: str, message: str) -> JSONResponse:
    error = APIErrorResponse(
        error={"code": code, "message": message, "request_id": f"req_{uuid4()}"}
    )
    response = JSONResponse(status_code=status_code, content=error.model_dump(mode="json"))
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["Vary"] = "Cookie"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _parse_analysis_id(value: str) -> UUID | None:
    if not value.startswith("an_"):
        return None
    try:
        return UUID(value.removeprefix("an_"))
    except ValueError:
        return None


@router.get("/{analysis_id}/reports/{report_format}")
def download_analysis_report(
    analysis_id: str,
    report_format: str,
    request: Request,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
) -> Response:
    """Generate an allowlisted report for one retained analysis owned by this session."""
    if report_format not in {"json", "sarif", "html", "pdf"}:
        return _error_response(
            422,
            "unsupported_report_format",
            "The requested report format is not supported.",
        )

    parsed_id = _parse_analysis_id(analysis_id)
    if parsed_id is None:
        return _error_response(404, "analysis_not_found", "The analysis was not found.")

    repository = AnalysisRepository(request.app.state.auth_runtime.session_factory)
    try:
        result = repository.get_completed_with_time(parsed_id, principal.user_id)
        if result is None:
            return _error_response(404, "analysis_not_found", "The analysis was not found.")
        analysis, generated_at = result
        report = build_analysis_report(analysis, generated_at=generated_at)
        if report_format == "json":
            body = serialize_json_report(report, max_bytes=MAX_REPORT_BYTES)
            media_type = "application/json"
            extension = "json"
        elif report_format == "sarif":
            body = serialize_json_value(build_sarif_report(report), max_bytes=MAX_REPORT_BYTES)
            media_type = "application/sarif+json"
            extension = "sarif"
        elif report_format == "html":
            body = serialize_html_report(report, max_bytes=MAX_REPORT_BYTES)
            media_type = "text/html"
            extension = "html"
        else:
            body = generate_pdf_report(report, max_bytes=MAX_REPORT_BYTES)
            media_type = "application/pdf"
            extension = "pdf"
    except ReportTooLarge:
        return _error_response(
            413,
            "report_too_large",
            "The generated report exceeds the allowed size.",
        )
    except Exception:
        return _error_response(
            503,
            "report_generation_failed",
            "The report is temporarily unavailable.",
        )

    response = Response(
        content=body,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="prooftest-analysis-an_{parsed_id}.{extension}"',
            "Cache-Control": "private, no-store",
            "Pragma": "no-cache",
            "Vary": "Cookie",
            "X-Content-Type-Options": "nosniff",
        },
    )
    if report_format == "html":
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'unsafe-inline'; img-src 'none'; "
            "font-src 'none'; connect-src 'none'; base-uri 'none'; "
            "form-action 'none'; frame-ancestors 'none'"
        )
    return response
