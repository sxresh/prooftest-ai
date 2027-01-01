"""Shared allowlisted data model for versioned analysis report exports."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import PureWindowsPath
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.languages import SUFFIXES

if TYPE_CHECKING:
    from backend.persistence.models import Analysis

REPORT_SCHEMA_VERSION = "1.0"
REPORT_GENERATOR_VERSION = "1.0.0"


class AnalysisReportFindingV1(BaseModel):
    """A source-free finding shape shared by all report serializers."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    rule_id: str = Field(min_length=1, max_length=32)
    origin: Literal["python_ast", "ruff", "analysis_engine"]
    title: str = Field(min_length=1, max_length=120)
    message: str = Field(min_length=1, max_length=500)
    severity: Literal["info", "warning", "error"]
    file_path: str = Field(min_length=1, max_length=512)
    line_start: int = Field(gt=0)
    line_end: int = Field(gt=0)
    column_start: int = Field(gt=0)
    source_location: str | None = Field(min_length=1)


class AnalysisReportV1(BaseModel):
    """Explicit versioned export contract; deliberately excludes ORM/source data."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["1.0"] = REPORT_SCHEMA_VERSION
    generator_version: Literal["1.0.0"] = REPORT_GENERATOR_VERSION
    generated_at: datetime
    analysis_id: str = Field(pattern=r"^an_[0-9a-f-]{36}$")
    status: Literal["completed"]
    created_at: datetime
    completed_at: datetime
    filename: str = Field(min_length=1, max_length=512)
    ruff_status: Literal[
        "completed",
        "skipped_empty",
        "skipped_syntax_error",
        "unavailable",
        "timed_out",
        "failed",
    ]
    findings_truncated: bool
    findings: tuple[AnalysisReportFindingV1, ...] = Field(max_length=100)

    @field_validator("filename")
    @classmethod
    def validate_relative_source_filename(cls, value: str) -> str:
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


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def build_analysis_report(analysis: Analysis, *, generated_at: datetime) -> AnalysisReportV1:
    """Map persisted completed-analysis fields into the report's explicit allowlist."""
    if analysis.finished_at is None or analysis.ruff_status is None:
        raise ValueError("completed analysis is missing reportable completion metadata")

    filename = analysis.source_name or ""
    findings = tuple(
        AnalysisReportFindingV1(
            rule_id=finding.rule_id,
            origin=finding.origin,
            title=finding.title,
            message=finding.description,
            severity=finding.severity,
            file_path=filename,
            line_start=finding.line_number,
            line_end=finding.line_number,
            column_start=finding.column_number,
            source_location=(f"{filename}:{finding.line_number}:{finding.column_number}"),
        )
        for finding in analysis.findings
    )
    return AnalysisReportV1(
        generated_at=max(_as_utc(generated_at), _as_utc(analysis.completed_at)),
        analysis_id=f"an_{analysis.id}",
        status="completed",
        created_at=_as_utc(analysis.created_at),
        completed_at=_as_utc(analysis.completed_at),
        filename=filename,
        ruff_status=analysis.ruff_status,
        findings_truncated=analysis.findings_truncated,
        findings=findings,
    )
