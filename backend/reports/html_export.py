"""Secure standalone HTML serialization for AnalysisReportV1."""

from __future__ import annotations

import re
from html import escape
from importlib.resources import files
from io import BytesIO
from pathlib import PureWindowsPath
from typing import Callable

from backend.reports.export_schema import AnalysisReportFindingV1, AnalysisReportV1
from backend.reports.json_export import MAX_REPORT_BYTES, ReportTooLarge

_TEMPLATE_PACKAGE = "backend.reports.templates"
_REPORT_TEMPLATE = "analysis_report_v1.html"
_FINDING_TEMPLATE = "analysis_finding_v1.html"
_TOKEN_PATTERN = re.compile(r"\{\{([A-Z_]+)\}\}")
_SEVERITY_ORDER = (("error", "Errors"), ("warning", "Warnings"), ("info", "Informational"))


def _display_value(value: object) -> str:
    if hasattr(value, "isoformat") and callable(value.isoformat):
        return str(value.isoformat())
    return str(value)


class _BoundedHTMLWriter:
    """UTF-8 output buffer that enforces its cap before every write."""

    def __init__(self, max_bytes: int) -> None:
        self._buffer = BytesIO()
        self._max_bytes = max_bytes

    def write(self, text: str) -> None:
        encoded = text.encode("utf-8")
        if self._buffer.tell() + len(encoded) > self._max_bytes:
            raise ReportTooLarge
        self._buffer.write(encoded)

    def getvalue(self) -> bytes:
        return self._buffer.getvalue()


def _read_template(name: str) -> str:
    return files(_TEMPLATE_PACKAGE).joinpath(name).read_text(encoding="utf-8")


def _write_template(
    template: str,
    values: dict[str, object],
    writer: _BoundedHTMLWriter,
    *,
    render_sections: Callable[[], None] | None = None,
) -> None:
    """Render text-node placeholders with HTML escaping and no raw-value path."""
    cursor = 0
    for match in _TOKEN_PATTERN.finditer(template):
        writer.write(template[cursor : match.start()])
        token = match.group(1)
        if token == "FINDING_SECTIONS" and render_sections is not None:
            render_sections()
        elif token in values:
            writer.write(escape(str(values[token]), quote=True))
        else:
            raise ValueError("HTML template contains an unsupported placeholder")
        cursor = match.end()
    writer.write(template[cursor:])


def _valid_source_location(finding: AnalysisReportFindingV1) -> str:
    """Reconstruct a display location only when its fields agree and are relative."""
    source_location = finding.source_location
    if not isinstance(source_location, str):
        return "Location unavailable"
    match = re.fullmatch(r"(.+):([1-9][0-9]*):([1-9][0-9]*)", source_location)
    if match is None:
        return "Location unavailable"
    path, line, column = match.groups()
    normalized_path = path.replace("\\", "/")
    windows_path = PureWindowsPath(path)
    if (
        normalized_path.startswith("/")
        or windows_path.drive
        or windows_path.is_absolute()
        or any(part in {"", ".", ".."} for part in normalized_path.split("/"))
        or any(ord(char) < 32 or ord(char) == 127 for char in normalized_path)
        or normalized_path != finding.file_path.replace("\\", "/")
        or int(line) != finding.line_start
        or finding.line_start != finding.line_end
        or int(column) != finding.column_start
    ):
        return "Location unavailable"
    return f"{normalized_path}:{line}:{column}"


def _render_finding_sections(
    findings: tuple[AnalysisReportFindingV1, ...],
    finding_template: str,
    writer: _BoundedHTMLWriter,
) -> None:
    grouped = {severity: [] for severity, _label in _SEVERITY_ORDER}
    for finding in findings:
        if finding.severity not in grouped:
            raise ValueError("finding severity has no HTML report section")
        grouped[finding.severity].append(finding)

    for severity, label in _SEVERITY_ORDER:
        group = grouped[severity]
        writer.write(f'<section aria-label="{label}"><h3>{label} ({len(group)})</h3>')
        for finding in group:
            _write_template(
                finding_template,
                {
                    "TITLE": finding.title,
                    "RULE_ID": finding.rule_id,
                    "ORIGIN": finding.origin,
                    "LOCATION": _valid_source_location(finding),
                    "MESSAGE": finding.message,
                },
                writer,
            )
        writer.write("</section>")


def serialize_html_report(report: AnalysisReportV1, *, max_bytes: int = MAX_REPORT_BYTES) -> bytes:
    """Render packaged v1 HTML templates, escaping every dynamic value as text."""
    writer = _BoundedHTMLWriter(max_bytes)
    report_template = _read_template(_REPORT_TEMPLATE)
    finding_template = _read_template(_FINDING_TEMPLATE)
    counts = {
        severity: sum(finding.severity == severity for finding in report.findings)
        for severity, _label in _SEVERITY_ORDER
    }
    values: dict[str, object] = {
        "ANALYSIS_ID": report.analysis_id,
        "SCHEMA_VERSION": report.schema_version,
        "GENERATED_AT": _display_value(report.generated_at),
        "CREATED_AT": _display_value(report.created_at),
        "COMPLETED_AT": _display_value(report.completed_at),
        "FILENAME": report.filename,
        "RUFF_STATUS": report.ruff_status,
        "TRUNCATION_STATUS": (
            "Findings were truncated."
            if report.findings_truncated
            else "All retained findings are shown."
        ),
        "FINDINGS_SUMMARY": (
            f"{len(report.findings)} finding(s): {counts['error']} error(s), "
            f"{counts['warning']} warning(s), {counts['info']} informational."
        ),
    }
    _write_template(
        report_template,
        values,
        writer,
        render_sections=lambda: _render_finding_sections(report.findings, finding_template, writer),
    )
    return writer.getvalue()
