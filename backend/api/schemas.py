"""Typed API request and response schemas for the approved v1 contract."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import PureWindowsPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.languages import SUFFIXES

MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_SOURCE_LINES = 50_000
MAX_FINDINGS = 100
MAX_SUGGESTIONS = 10
MAX_RESPONSE_BYTES = 256 * 1024
MAX_FILENAME_LENGTH = 512
MAX_HISTORY_PAGE_SIZE = 50

AnalysisStatus = Literal["completed"]
FindingOrigin = Literal["python_ast", "ruff", "analysis_engine"]
FindingSeverity = Literal["info", "warning", "error"]
AiAssistanceStatus = Literal["not_requested", "completed", "unavailable"]
RuffStatus = Literal[
    "completed",
    "skipped_empty",
    "skipped_syntax_error",
    "unavailable",
    "timed_out",
    "failed",
]


class APIModel(BaseModel):
    """Base model that rejects unknown fields and implicit type coercion."""

    model_config = ConfigDict(extra="forbid", strict=True)


class AnalysisSourceRequest(APIModel):
    """One text Python source file supplied for static analysis."""

    kind: Literal["text"]
    filename: str = Field(min_length=1, max_length=MAX_FILENAME_LENGTH)
    source_text: str

    @field_validator("filename")
    @classmethod
    def validate_filename(cls, value: str) -> str:
        normalized = value.replace("\\", "/")
        windows_path = PureWindowsPath(value)
        parts = normalized.split("/")
        if (
            any(ord(character) < 32 or ord(character) == 127 for character in value)
            or normalized.startswith("/")
            or windows_path.drive
            or windows_path.is_absolute()
            or any(part in {"", ".", ".."} for part in parts)
            or not parts[-1].endswith(SUFFIXES)
        ):
            raise ValueError("filename must be a safe relative source path")
        return normalized

    @field_validator("source_text")
    @classmethod
    def validate_source_limits(cls, value: str) -> str:
        try:
            source_size = len(value.encode("utf-8"))
        except UnicodeEncodeError as error:
            raise ValueError("source_text must contain valid Unicode text") from error

        if source_size > MAX_SOURCE_BYTES:
            raise ValueError("source_text exceeds the 2 MiB limit")
        if len(value.splitlines()) > MAX_SOURCE_LINES:
            raise ValueError("source_text exceeds the 50,000-line limit")
        return value


class AnalysisRequest(APIModel):
    """Request body for POST /api/v1/analyses."""

    source: AnalysisSourceRequest
    include_ai_explanation: bool = False


class FindingResponse(APIModel):
    """Deterministic AST/Ruff finding with source provenance."""

    finding_id: str = Field(min_length=1)
    category: Literal["static_analysis"]
    rule_id: str = Field(min_length=1, max_length=32)
    origin: FindingOrigin
    title: str = Field(min_length=1, max_length=120)
    message: str = Field(min_length=1, max_length=500)
    severity: FindingSeverity
    file_path: str = Field(min_length=1, max_length=MAX_FILENAME_LENGTH)
    line_start: int = Field(gt=0)
    line_end: int = Field(gt=0)
    column_start: int = Field(gt=0)
    source_location: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_line_range(self) -> FindingResponse:
        if self.line_end != self.line_start:
            raise ValueError("line_start and line_end must match for engine findings")
        return self


class SuggestionResponse(APIModel):
    """Advisory AI suggestion; kept separate from deterministic findings."""

    suggestion_id: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=2000)
    advisory: Literal[True]
    model_identifier: str = Field(min_length=1, max_length=120)


class AIAssistanceResponse(APIModel):
    """Externally visible AI state; persistence-only pending is excluded."""

    status: AiAssistanceStatus
    code: str | None = Field(max_length=80)


class AnalysisResponse(APIModel):
    """Successful synchronous analysis response (HTTP 201)."""

    request_id: str = Field(min_length=1)
    analysis_id: str = Field(min_length=1)
    status: AnalysisStatus
    created_at: datetime
    completed_at: datetime
    filename: str = Field(min_length=1, max_length=MAX_FILENAME_LENGTH)
    ruff_status: RuffStatus
    ruff_message: str | None = Field(max_length=500)
    findings_truncated: bool
    findings: list[FindingResponse] = Field(max_length=MAX_FINDINGS)
    suggestions: list[SuggestionResponse] = Field(max_length=MAX_SUGGESTIONS)
    ai_assistance: AIAssistanceResponse

    @field_validator("created_at", "completed_at")
    @classmethod
    def require_utc_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("timestamps must be timezone-aware UTC values")
        return value

    @model_validator(mode="after")
    def validate_response_size(self) -> AnalysisResponse:
        if len(self.model_dump_json().encode("utf-8")) > MAX_RESPONSE_BYTES:
            raise ValueError("analysis response exceeds the 256 KiB limit")
        return self


class AnalysisHistoryItem(APIModel):
    """Metadata-only item in the authenticated user's completed history."""

    analysis_id: str = Field(min_length=1)
    status: AnalysisStatus
    filename: str = Field(min_length=1, max_length=MAX_FILENAME_LENGTH)
    created_at: datetime
    completed_at: datetime
    finding_count: int = Field(ge=0, le=MAX_FINDINGS)
    suggestion_count: int = Field(ge=0, le=MAX_SUGGESTIONS)
    ruff_status: RuffStatus
    findings_truncated: bool
    ai_status: AiAssistanceStatus

    @field_validator("created_at", "completed_at")
    @classmethod
    def require_utc_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("timestamps must be timezone-aware UTC values")
        return value


class AnalysisHistoryResponse(APIModel):
    """Cursor-paginated completed analysis history."""

    items: list[AnalysisHistoryItem] = Field(max_length=MAX_HISTORY_PAGE_SIZE)
    next_cursor: str | None


class APIError(APIModel):
    """Minimal safe public error fields; messages are fixed server-generated text."""

    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    request_id: str = Field(min_length=1)


class APIErrorResponse(APIModel):
    """Standard safe error response envelope."""

    error: APIError


class CSRFTokenResponse(APIModel):
    """Authenticated CSRF bootstrap response."""

    csrf_token: str = Field(min_length=1)
