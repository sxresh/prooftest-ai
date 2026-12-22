"""Bounded JSON serialization for AnalysisReportV1."""

from __future__ import annotations

import json
from io import BytesIO

from backend.reports.export_schema import AnalysisReportV1

MAX_REPORT_BYTES = 5 * 1024 * 1024


class ReportTooLarge(Exception):
    """Raised as soon as serialized output would exceed the configured cap."""


def serialize_json_value(value: object, *, max_bytes: int = MAX_REPORT_BYTES) -> bytes:
    """Serialize a JSON value incrementally into a bounded buffer."""
    output = BytesIO()
    encoder = json.JSONEncoder(
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
    for text_chunk in encoder.iterencode(value):
        encoded_chunk = text_chunk.encode("utf-8")
        if output.tell() + len(encoded_chunk) > max_bytes:
            raise ReportTooLarge
        output.write(encoded_chunk)
    return output.getvalue()


def serialize_json_report(report: AnalysisReportV1, *, max_bytes: int = MAX_REPORT_BYTES) -> bytes:
    """Serialize AnalysisReportV1, returning no partial output when it exceeds the cap."""
    return serialize_json_value(report.model_dump(mode="json"), max_bytes=max_bytes)
