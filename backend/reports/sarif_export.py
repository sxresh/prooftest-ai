"""SARIF 2.1.0 mapping for the shared analysis report model."""

from __future__ import annotations

import re
from pathlib import PureWindowsPath
from urllib.parse import quote

from backend.reports.export_schema import AnalysisReportV1

SARIF_SCHEMA_URI = "https://json.schemastore.org/sarif-2.1.0.json"
SARIF_VERSION = "2.1.0"
TOOL_NAME = "ProofTest AI Static Analysis"
TOOL_VERSION = "1.0.0"

_SEVERITY_LEVELS = {"error": "error", "warning": "warning", "info": "note"}
_ORIGIN_PROPERTIES = {
    "python_ast": {"prooftestOrigin": "python_ast"},
    "ruff": {"prooftestOrigin": "ruff"},
    "analysis_engine": {"prooftestOrigin": "analysis_engine"},
}
_SOURCE_LOCATION_PATTERN = re.compile(r"^(.+):([1-9][0-9]*):([1-9][0-9]*)$")


def _relative_uri(file_path: str) -> str:
    """Validate and URI-encode a relative POSIX-style source path."""
    normalized = file_path.replace("\\", "/")
    windows_path = PureWindowsPath(file_path)
    parts = normalized.split("/")
    if (
        not normalized
        or normalized.startswith("/")
        or windows_path.drive
        or windows_path.is_absolute()
        or any(part in {"", ".", ".."} for part in parts)
        or any(ord(character) < 32 or ord(character) == 127 for character in normalized)
    ):
        raise ValueError("finding path is not a safe relative path")
    return quote(normalized, safe="/-._~")


def _sarif_location(finding) -> dict[str, object] | None:
    """Return a region only when its source location agrees with validated fields."""
    if not isinstance(finding.source_location, str):
        return None
    match = _SOURCE_LOCATION_PATTERN.fullmatch(finding.source_location)
    if match is None:
        return None
    path, line, column = match.groups()
    try:
        uri = _relative_uri(path)
    except ValueError:
        return None
    if (
        path.replace("\\", "/") != finding.file_path.replace("\\", "/")
        or int(line) != finding.line_start
        or finding.line_start != finding.line_end
        or int(column) != finding.column_start
    ):
        return None
    return {
        "physicalLocation": {
            "artifactLocation": {"uri": uri},
            "region": {"startLine": int(line), "startColumn": int(column)},
        }
    }


def build_sarif_report(report: AnalysisReportV1) -> dict[str, object]:
    """Build a SARIF 2.1.0 document without source text or machine paths."""
    rule_ids = sorted({finding.rule_id for finding in report.findings})
    rules = [
        {
            "id": rule_id,
            "shortDescription": {"text": "Static analysis finding."},
        }
        for rule_id in rule_ids
    ]
    results: list[dict[str, object]] = []
    for finding in report.findings:
        if finding.severity not in _SEVERITY_LEVELS:
            raise ValueError("finding severity has no SARIF mapping")
        if finding.origin not in _ORIGIN_PROPERTIES:
            raise ValueError("finding origin has no SARIF mapping")

        result: dict[str, object] = {
            "ruleId": finding.rule_id,
            "level": _SEVERITY_LEVELS[finding.severity],
            "message": {"text": finding.message},
            "properties": dict(_ORIGIN_PROPERTIES[finding.origin]),
        }
        location = _sarif_location(finding)
        if location is not None:
            result["locations"] = [location]
        else:
            result["properties"] = {
                **_ORIGIN_PROPERTIES[finding.origin],
                "prooftestLocationStatus": "omitted_invalid_or_missing",
            }
        results.append(result)

    return {
        "$schema": SARIF_SCHEMA_URI,
        "version": SARIF_VERSION,
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": TOOL_NAME,
                        "semanticVersion": TOOL_VERSION,
                        "rules": rules,
                    }
                },
                "results": results,
                "properties": {
                    "prooftestReportSchemaVersion": report.schema_version,
                    "prooftestAnalysisId": report.analysis_id,
                    "prooftestGeneratedAt": report.generated_at.isoformat(),
                    "prooftestFindingsTruncated": report.findings_truncated,
                },
            }
        ],
    }
