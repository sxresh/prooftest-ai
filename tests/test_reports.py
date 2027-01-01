"""Focused API tests for on-demand JSON analysis exports."""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from html import escape
from html.parser import HTMLParser
from importlib.resources import as_file, files
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft7Validator, FormatChecker
from reportlab.pdfbase.ttfonts import TTFont
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from backend.api.app import create_app
from backend.api.dependencies import SESSION_COOKIE_NAME
from backend.api.schemas import FindingResponse
from backend.core.config import Settings
from backend.persistence.models import Analysis, Base, Finding, Suggestion, User
from backend.reports.export_schema import (
    AnalysisReportFindingV1,
    AnalysisReportV1,
)
from backend.reports.html_export import serialize_html_report
from backend.reports.json_export import ReportTooLarge, serialize_json_report
from backend.reports.pdf_export import (
    PDFGenerationError,
    PDFGenerationTimeout,
    _BoundedPDFBuffer,
    _build_pdf,
    _escaped_paragraph_text,
    _group_findings,
    _run_supervised_worker,
    _safe_pdf_text,
    _source_location,
    _worker_environment,
)
from backend.reports.sarif_export import build_sarif_report
from backend.security.tokens import CSRFKeyRing

ORIGIN = "https://reports.example.test"
SARIF_SCHEMA_PATH = Path(__file__).parent / "schemas" / "sarif-2.1.0.json"
# Official OASIS SARIF 2.1.0 distribution; vendored to keep pytest validation offline.
SARIF_SCHEMA_SOURCE = (
    "https://docs.oasis-open.org/sarif/sarif/v2.1.0/os/schemas/sarif-schema-2.1.0.json"
)
TEST_FERNET_KEY = base64.urlsafe_b64encode(b"r" * 32)
SETTINGS = Settings(
    database_url="sqlite+pysqlite:///:memory:",
    google_oidc_client_id="reports-test-client",
    google_oidc_client_secret="reports-test-secret",
    google_oidc_redirect_uri=f"{ORIGIN}/auth/callback",
    frontend_origins=(ORIGIN,),
    pkce_encryption_keys=(TEST_FERNET_KEY,),
    csrf_key_ring=CSRFKeyRing("active", {"active": b"c" * 32}, {}),
)


@pytest.fixture
def report_client():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    app = create_app(
        settings=SETTINGS,
        database_engine_factory=lambda _settings: engine,
        provider_transport=httpx.MockTransport(lambda _request: httpx.Response(404)),
    )
    with TestClient(app, base_url=f"{ORIGIN}/") as client:
        runtime = app.state.auth_runtime
        with runtime.session_factory.begin() as db:
            user = User(oidc_issuer="https://issuer.example", oidc_subject="reports-owner")
            db.add(user)
            db.flush()
            user_id = user.id
        credentials = runtime.sessions.create_session(user_id)
        client.cookies.set(
            SESSION_COOKIE_NAME,
            credentials.session_token,
            domain="reports.example.test",
            path="/",
        )
        yield client, app, user_id
    engine.dispose()


def _insert_analysis(app, owner_id: UUID, *, expires_at: datetime | None = None) -> str:
    now = datetime.now(UTC)
    analysis_id = uuid4()
    with app.state.auth_runtime.session_factory.begin() as db:
        analysis = Analysis(
            id=analysis_id,
            owner_user_id=owner_id,
            status="completed",
            source_kind="text",
            source_name="src/sample.py",
            include_ai_explanation=False,
            created_at=now - timedelta(minutes=1),
            lease_expires_at=None,
            finished_at=now,
            retention_expires_at=expires_at or now + timedelta(days=30),
            ruff_status="completed",
            ruff_message="excluded diagnostic sentinel",
            ai_status="not_requested",
        )
        analysis.findings.append(
            Finding(
                ordinal=0,
                category="static_analysis",
                rule_id="AST100",
                origin="python_ast",
                severity="warning",
                title="Function needs a docstring",
                description="Add a short docstring.",
                line_number=4,
                column_number=1,
            )
        )
        analysis.suggestions.append(
            Suggestion(
                ordinal=0,
                text="excluded source-like suggestion sentinel",
                advisory=True,
                model_identifier="test-model",
            )
        )
        db.add(analysis)
    return f"an_{analysis_id}"


def _analysis_url(analysis_id: str, report_format: str = "json") -> str:
    return f"/api/v1/analyses/{analysis_id}/reports/{report_format}"


def _assert_error(response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "request_id"}
    assert body["error"]["code"] == code
    assert UUID(body["error"]["request_id"].removeprefix("req_"))


@pytest.mark.parametrize("report_format", ["json", "sarif", "html", "pdf"])
@pytest.mark.parametrize("analysis_id", ["missing", "an_not-a-valid-uuid"])
def test_report_routes_hide_missing_and_invalid_analysis_ids(
    report_client, report_format: str, analysis_id: str
) -> None:
    client, _app, _owner_id = report_client

    response = client.get(_analysis_url(analysis_id, report_format))

    _assert_error(response, 404, "analysis_not_found")


@pytest.mark.parametrize("report_format", ["json", "sarif", "html", "pdf"])
def test_every_report_format_requires_authentication(report_client, report_format: str) -> None:
    client, app, owner_id = report_client
    analysis_id = _insert_analysis(app, owner_id)
    client.cookies.clear()

    response = client.get(_analysis_url(analysis_id, report_format))

    _assert_error(response, 401, "unauthenticated")


@pytest.mark.parametrize("report_format", ["json", "sarif", "html", "pdf"])
@pytest.mark.parametrize("state", ["foreign", "expired", "deleted"])
def test_every_report_format_hides_unavailable_analyses(
    report_client, report_format: str, state: str
) -> None:
    client, app, owner_id = report_client
    analysis_owner_id = owner_id
    expires_at = None
    if state == "foreign":
        runtime = app.state.auth_runtime
        with runtime.session_factory.begin() as db:
            other = User(oidc_issuer="https://issuer.example", oidc_subject="foreign-report-owner")
            db.add(other)
            db.flush()
            analysis_owner_id = other.id
    elif state == "expired":
        expires_at = datetime.now(UTC) - timedelta(seconds=1)
    analysis_id = _insert_analysis(app, analysis_owner_id, expires_at=expires_at)
    if state == "deleted":
        with app.state.auth_runtime.session_factory.begin() as db:
            db.delete(db.get(Analysis, UUID(analysis_id.removeprefix("an_"))))

    response = client.get(_analysis_url(analysis_id, report_format))

    _assert_error(response, 404, "analysis_not_found")


def test_reversed_legacy_times_are_bounded_without_rewriting_history(report_client):
    client, app, owner_id = report_client
    analysis_id = _insert_analysis(app, owner_id)
    key = UUID(analysis_id.removeprefix("an_"))
    factory = app.state.auth_runtime.session_factory
    with factory.begin() as db:
        row = db.get(Analysis, key)
        original = row.created_at - timedelta(seconds=4, microseconds=149031)
        row.finished_at = original

    detail = client.get(f"/api/v1/analyses/{analysis_id}").json()
    history = client.get("/api/v1/analyses").json()["items"][0]
    report = client.get(_analysis_url(analysis_id)).json()
    start = datetime.fromisoformat(report["created_at"])
    for record in (detail, history, report):
        assert datetime.fromisoformat(record["completed_at"]) == start
    assert datetime.fromisoformat(report["generated_at"]) >= start
    html = client.get(_analysis_url(analysis_id, "html")).text
    assert html.count(start.isoformat()) >= 2
    with factory() as db:
        assert db.get(Analysis, key).finished_at == original


def test_json_report_download_is_owner_scoped_and_allowlisted(report_client) -> None:
    client, app, owner_id = report_client
    analysis_id = _insert_analysis(app, owner_id)

    response = client.get(_analysis_url(analysis_id))

    assert response.status_code == 200
    report = response.json()
    assert set(report) == {
        "schema_version",
        "generator_version",
        "generated_at",
        "analysis_id",
        "status",
        "created_at",
        "completed_at",
        "filename",
        "ruff_status",
        "findings_truncated",
        "findings",
    }
    assert report["schema_version"] == "1.0"
    assert report["generator_version"] == "1.0.0"
    assert report["analysis_id"] == analysis_id
    assert report["filename"] == "src/sample.py"
    assert set(report["findings"][0]) == {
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
    }
    assert report["findings"][0]["source_location"] == "src/sample.py:4:1"
    assert "source_text" not in response.text
    assert "source-like" not in response.text
    assert "excluded diagnostic sentinel" not in response.text
    assert "owner_user_id" not in response.text
    assert "suggestions" not in report
    assert response.headers["content-type"] == "application/json"
    assert response.headers["content-disposition"] == (
        f'attachment; filename="prooftest-analysis-{analysis_id}.json"'
    )
    assert response.headers["cache-control"] == "private, no-store"
    assert "Cookie" in response.headers["vary"].split(", ")
    assert response.headers["x-content-type-options"] == "nosniff"


def test_submitted_source_and_line_excerpts_never_appear_in_reports(report_client) -> None:
    client, app, _owner_id = report_client
    source_lines = (
        "# SOURCE_LEAK_COMMENT_6A",
        "def source_leak_function_6a():",
        '    source_leak_variable_6a = "SOURCE_LEAK_STRING_6A"',
        "    return source_leak_variable_6a",
        'source_line_sentinel_6a = "SOURCE_LINE_SENTINEL_6A"',
    )
    source = "\n".join(source_lines) + "\n"
    csrf_response = client.get("/auth/csrf", headers={"Origin": ORIGIN})
    assert csrf_response.status_code == 200
    response = client.post(
        "/api/v1/analyses",
        headers={"Origin": ORIGIN, "X-CSRF-Token": csrf_response.json()["csrf_token"]},
        json={
            "source": {
                "kind": "text",
                "filename": "src/source_leak_file_6a.py",
                "source_text": source,
            },
            "include_ai_explanation": True,
        },
    )
    assert response.status_code == 201
    result = response.json()
    assert result["ai_assistance"] == {"status": "unavailable", "code": "ai_not_enabled"}
    assert result["suggestions"] == []
    analysis_id = result["analysis_id"]

    for report_format in ("json", "sarif", "html", "pdf"):
        exported = client.get(_analysis_url(analysis_id, report_format))
        assert exported.status_code == 200
        payload = (
            exported.content.decode("utf-8")
            if report_format != "pdf"
            else exported.content.decode("latin-1")
        )
        assert source not in payload
        assert "SOURCE_LEAK_COMMENT_6A" not in payload
        assert "SOURCE_LEAK_STRING_6A" not in payload
        assert "SOURCE_LINE_SENTINEL_6A" not in payload
        assert all(line not in payload for line in source_lines)

    with app.state.auth_runtime.session_factory() as db:
        analysis = db.get(Analysis, UUID(analysis_id.removeprefix("an_")))
        assert analysis is not None
        assert analysis.source_name == "src/source_leak_file_6a.py"
        assert "source_text" not in Analysis.__table__.columns


@pytest.mark.parametrize("report_format", ["json", "sarif", "html", "pdf"])
def test_exports_omit_database_finding_ids_and_keep_rule_ids(
    report_client, report_format: str
) -> None:
    client, app, owner_id = report_client
    analysis_id = _insert_analysis(app, owner_id)

    response = client.get(_analysis_url(analysis_id, report_format))

    assert response.status_code == 200
    assert b"finding_id" not in response.content
    assert b"fd_" not in response.content
    assert b"AST100" in response.content
    # Finding IDs remain part of the existing analysis API response model.
    assert "finding_id" in FindingResponse.model_fields


@pytest.mark.parametrize("report_format", ["json", "sarif", "html", "pdf"])
def test_exports_preserve_source_derived_diagnostic_identifiers(
    report_format: str, monkeypatch
) -> None:
    import reportlab.platypus

    identifier = "source_derived_function_6a"
    report = _sample_report()
    finding = report.findings[0].model_copy(
        update={
            "title": f"Function '{identifier}' has no docstring",
            "message": f"Review function '{identifier}' carefully.",
        }
    )
    report = report.model_copy(update={"findings": (finding,)})

    if report_format == "json":
        serialized = serialize_json_report(report).decode("utf-8")
    elif report_format == "sarif":
        serialized = json.dumps(build_sarif_report(report), ensure_ascii=False)
    elif report_format == "html":
        serialized = serialize_html_report(report).decode("utf-8")
    else:
        paragraph_inputs: list[str] = []
        original_paragraph = reportlab.platypus.Paragraph

        def capture_paragraph(text, *args, **kwargs):
            paragraph_inputs.append(text)
            return original_paragraph(text, *args, **kwargs)

        monkeypatch.setattr(reportlab.platypus, "Paragraph", capture_paragraph)
        _build_pdf(report, 5 * 1024 * 1024)
        serialized = "\n".join(paragraph_inputs)

    assert identifier in serialized
    assert "Review function" in serialized


def test_json_report_requires_authentication(report_client) -> None:
    client, app, owner_id = report_client
    analysis_id = _insert_analysis(app, owner_id)
    client.cookies.clear()

    response = client.get(_analysis_url(analysis_id))

    _assert_error(response, 401, "unauthenticated")


def test_json_report_hides_foreign_owned_analysis(report_client) -> None:
    client, app, _owner_id = report_client
    runtime = app.state.auth_runtime
    with runtime.session_factory.begin() as db:
        other = User(oidc_issuer="https://issuer.example", oidc_subject="other-report-owner")
        db.add(other)
        db.flush()
        other_id = other.id
    analysis_id = _insert_analysis(app, other_id)

    response = client.get(_analysis_url(analysis_id))

    _assert_error(response, 404, "analysis_not_found")


@pytest.mark.parametrize("expired", [True, False], ids=["expired", "deleted"])
def test_json_report_hides_expired_or_deleted_analysis(report_client, expired: bool) -> None:
    client, app, owner_id = report_client
    analysis_id = _insert_analysis(
        app,
        owner_id,
        expires_at=datetime.now(UTC) - timedelta(seconds=1) if expired else None,
    )
    if not expired:
        with app.state.auth_runtime.session_factory.begin() as db:
            db.delete(db.get(Analysis, UUID(analysis_id.removeprefix("an_"))))

    response = client.get(_analysis_url(analysis_id))

    _assert_error(response, 404, "analysis_not_found")


def test_json_report_rejects_unsupported_format(report_client) -> None:
    client, app, owner_id = report_client
    analysis_id = _insert_analysis(app, owner_id)

    response = client.get(_analysis_url(analysis_id, "docx"))

    _assert_error(response, 422, "unsupported_report_format")


def test_pdf_route_hides_generation_failure_and_returns_no_partial_download(
    report_client, monkeypatch
) -> None:
    client, app, owner_id = report_client
    analysis_id = _insert_analysis(app, owner_id)

    def fail_generation(*_args, **_kwargs):
        raise RuntimeError("private worker diagnostic must not escape")

    monkeypatch.setattr("backend.api.reports.generate_pdf_report", fail_generation)

    response = client.get(_analysis_url(analysis_id, "pdf"))

    _assert_error(response, 503, "report_generation_failed")
    assert "private worker diagnostic" not in response.text
    assert "content-disposition" not in response.headers
    assert "application/pdf" not in response.headers.get("content-type", "")


def test_json_report_enforces_output_limit_during_serialization(report_client, monkeypatch) -> None:
    client, app, owner_id = report_client
    analysis_id = _insert_analysis(app, owner_id)
    monkeypatch.setattr("backend.api.reports.MAX_REPORT_BYTES", 32)

    response = client.get(_analysis_url(analysis_id))

    _assert_error(response, 413, "report_too_large")


def _sample_report(
    *,
    severity: str = "warning",
    origin: str = "python_ast",
    source_location: str | None = "src/sample.py:4:1",
    file_path: str = "src/sample.py",
    rule_id: str = "AST100",
) -> AnalysisReportV1:
    now = datetime(2026, 12, 17, tzinfo=UTC)
    finding = AnalysisReportFindingV1(
        rule_id=rule_id,
        origin=origin,
        title="Example finding",
        message="Review this finding.",
        severity=severity,
        file_path=file_path,
        line_start=4,
        line_end=4,
        column_start=1,
        source_location=source_location,
    )
    return AnalysisReportV1(
        generated_at=now,
        analysis_id="an_11111111-1111-4111-8111-111111111111",
        status="completed",
        created_at=now,
        completed_at=now,
        filename=file_path,
        ruff_status="completed",
        findings_truncated=False,
        findings=(finding,),
    )


def test_sarif_download_has_21_structure_and_safe_headers(report_client) -> None:
    client, app, owner_id = report_client
    analysis_id = _insert_analysis(app, owner_id)

    response = client.get(_analysis_url(analysis_id, "sarif"))

    assert response.status_code == 200
    sarif = response.json()
    assert sarif["$schema"] == "https://json.schemastore.org/sarif-2.1.0.json"
    assert sarif["version"] == "2.1.0"
    assert len(sarif["runs"]) == 1
    run = sarif["runs"][0]
    assert run["tool"]["driver"]["name"] == "ProofTest AI Static Analysis"
    assert run["tool"]["driver"]["semanticVersion"] == "1.0.0"
    assert run["results"][0]["ruleId"] == "AST100"
    assert run["results"][0]["message"] == {"text": "Add a short docstring."}
    assert run["results"][0]["locations"][0]["physicalLocation"] == {
        "artifactLocation": {"uri": "src/sample.py"},
        "region": {"startLine": 4, "startColumn": 1},
    }
    assert response.headers["content-type"] == "application/sarif+json"
    assert response.headers["content-disposition"] == (
        f'attachment; filename="prooftest-analysis-{analysis_id}.sarif"'
    )
    assert response.headers["cache-control"] == "private, no-store"
    assert "Cookie" in response.headers["vary"].split(", ")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "excluded diagnostic sentinel" not in response.text
    assert "source-like suggestion sentinel" not in response.text
    assert "source_text" not in response.text
    assert "owner_user_id" not in response.text


@pytest.mark.parametrize(
    ("severity", "expected_level"),
    [("error", "error"), ("warning", "warning"), ("info", "note")],
)
def test_sarif_maps_every_severity(severity: str, expected_level: str) -> None:
    sarif = build_sarif_report(_sample_report(severity=severity))

    assert sarif["runs"][0]["results"][0]["level"] == expected_level


@pytest.mark.parametrize(
    ("origin", "expected_origin"),
    [
        ("python_ast", "python_ast"),
        ("ruff", "ruff"),
        ("analysis_engine", "analysis_engine"),
    ],
)
def test_sarif_maps_every_finding_origin(origin: str, expected_origin: str) -> None:
    sarif = build_sarif_report(_sample_report(origin=origin))

    assert sarif["runs"][0]["results"][0]["properties"]["prooftestOrigin"] == expected_origin


def test_sarif_rule_descriptors_and_identifiers_are_stable() -> None:
    first = _sample_report(rule_id="RUFF001").findings[0]
    second = _sample_report(rule_id="AST100").findings[0]
    report = _sample_report()
    sarif = build_sarif_report(report.model_copy(update={"findings": (first, second)}))
    driver = sarif["runs"][0]["tool"]["driver"]

    assert [rule["id"] for rule in driver["rules"]] == ["AST100", "RUFF001"]
    assert [rule["shortDescription"]["text"] for rule in driver["rules"]] == [
        "Static analysis finding.",
        "Static analysis finding.",
    ]
    assert {result["ruleId"] for result in sarif["runs"][0]["results"]} == {
        "AST100",
        "RUFF001",
    }


def test_sarif_encodes_relative_paths_and_omits_invalid_locations() -> None:
    safe = build_sarif_report(
        _sample_report(file_path="src/sample file.py", source_location="src/sample file.py:4:1")
    )
    safe_location = safe["runs"][0]["results"][0]["locations"][0]
    assert safe_location["physicalLocation"]["artifactLocation"]["uri"] == ("src/sample%20file.py")

    for source_location in (None, "/machine/private/sample.py:4:1", "src/sample.py:0:1"):
        invalid = build_sarif_report(_sample_report(source_location=source_location))
        result = invalid["runs"][0]["results"][0]
        assert "locations" not in result
        assert result["properties"]["prooftestLocationStatus"] == "omitted_invalid_or_missing"
        assert result["ruleId"] == "AST100"


def test_sarif_hides_foreign_owned_analysis(report_client) -> None:
    client, app, _owner_id = report_client
    runtime = app.state.auth_runtime
    with runtime.session_factory.begin() as db:
        other = User(oidc_issuer="https://issuer.example", oidc_subject="other-sarif-owner")
        db.add(other)
        db.flush()
        other_id = other.id
    analysis_id = _insert_analysis(app, other_id)

    response = client.get(_analysis_url(analysis_id, "sarif"))

    _assert_error(response, 404, "analysis_not_found")


def test_sarif_hides_expired_analysis(report_client) -> None:
    client, app, owner_id = report_client
    analysis_id = _insert_analysis(
        app,
        owner_id,
        expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )

    response = client.get(_analysis_url(analysis_id, "sarif"))

    _assert_error(response, 404, "analysis_not_found")


def test_sarif_enforces_output_limit_during_serialization(report_client, monkeypatch) -> None:
    client, app, owner_id = report_client
    analysis_id = _insert_analysis(app, owner_id)
    monkeypatch.setattr("backend.api.reports.MAX_REPORT_BYTES", 32)

    response = client.get(_analysis_url(analysis_id, "sarif"))

    _assert_error(response, 413, "report_too_large")


@pytest.fixture(scope="module")
def sarif_schema_validator() -> Draft7Validator:
    """Load the vendored official OASIS schema without network resolution."""
    schema = json.loads(SARIF_SCHEMA_PATH.read_text(encoding="utf-8"))
    assert schema["title"] == "Static Analysis Results Format (SARIF) Version 2.1.0 JSON Schema"
    assert schema["$id"].endswith("/sarif-schema-2.1.0.json")
    assert schema["properties"]["version"]["enum"] == ["2.1.0"]
    assert SARIF_SCHEMA_SOURCE.endswith("/sarif-schema-2.1.0.json")

    def references_are_local(value: object) -> bool:
        if isinstance(value, dict):
            return all(
                reference.startswith("#")
                for key, reference in value.items()
                if key == "$ref" and isinstance(reference, str)
            ) and all(references_are_local(item) for item in value.values())
        if isinstance(value, list):
            return all(references_are_local(item) for item in value)
        return True

    assert references_are_local(schema)
    Draft7Validator.check_schema(schema)
    return Draft7Validator(schema, format_checker=FormatChecker())


@pytest.mark.parametrize("origin", ["python_ast", "ruff", "analysis_engine"])
@pytest.mark.parametrize("severity", ["error", "warning", "info"])
@pytest.mark.parametrize("source_location", ["src/sample.py:4:1", None])
def test_sarif_documents_validate_against_official_oasis_schema(
    sarif_schema_validator: Draft7Validator,
    origin: str,
    severity: str,
    source_location: str | None,
) -> None:
    document = build_sarif_report(
        _sample_report(origin=origin, severity=severity, source_location=source_location)
    )

    sarif_schema_validator.validate(document)


class _HTMLAuditParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[str] = []
        self.attributes: list[tuple[str, str | None]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        self.attributes.extend(attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        self.attributes.extend(attrs)


def test_html_report_is_standalone_and_contains_static_analysis_content() -> None:
    report = _sample_report()
    html = serialize_html_report(report).decode("utf-8")

    assert html.startswith("<!doctype html>")
    assert "ProofTest AI" in html
    assert "Static Analysis Report" in html
    assert report.analysis_id in html
    assert report.schema_version in html
    assert report.generated_at.isoformat() in html
    assert report.created_at.isoformat() in html
    assert report.completed_at.isoformat() in html
    assert report.filename in html
    assert "Ruff status" in html and "completed" in html
    assert "All retained findings are shown." in html
    assert "1 finding(s): 0 error(s), 1 warning(s), 0 informational." in html
    assert "Warnings (1)" in html
    assert "AST100" in html and "python_ast" in html
    assert "Review this finding." in html
    assert "src/sample.py:4:1" in html
    assert "Submitted code was not executed." in html
    assert "test execution" not in html.lower()
    assert "coverage" not in html.lower()
    assert "ProofTest AI — Static Analysis Report" in html
    assert "AST100</code> · <strong>Origin:" in html

    parser = _HTMLAuditParser()
    parser.feed(html)
    parser.close()
    assert "script" not in parser.tags
    assert "form" not in parser.tags
    assert not any(name.lower().startswith("on") for name, _value in parser.attributes)
    assert not re.search(r"\b(?:href|src)\s*=|https?://|url\s*\(", html, re.IGNORECASE)


def test_html_escapes_hostile_strings_in_all_dynamic_text_fields() -> None:
    hostile = '<img src=x onerror="alert(1)"><script>alert(2)</script>'
    base = _sample_report()
    finding = base.findings[0].model_copy(
        update={
            "title": hostile,
            "rule_id": hostile,
            "origin": hostile,
            "message": hostile,
            "file_path": f"{hostile}.py",
            "source_location": f"{hostile}.py:4:1",
        }
    )
    report = base.model_copy(
        update={
            "analysis_id": hostile,
            "schema_version": hostile,
            "generated_at": hostile,
            "created_at": hostile,
            "completed_at": hostile,
            "filename": f"{hostile}.py",
            "ruff_status": hostile,
            "findings": (finding,),
        }
    )

    html = serialize_html_report(report).decode("utf-8")
    parser = _HTMLAuditParser()
    parser.feed(html)
    parser.close()

    assert hostile not in html
    assert escape(hostile, quote=True) in html
    assert "script" not in parser.tags
    assert "img" not in parser.tags
    assert not any(name.lower().startswith("on") for name, _value in parser.attributes)


def test_html_report_excludes_source_suggestions_and_diagnostic_messages(report_client) -> None:
    client, app, owner_id = report_client
    analysis_id = _insert_analysis(app, owner_id)

    response = client.get(_analysis_url(analysis_id, "html"))

    assert response.status_code == 200
    assert "source_text" not in response.text
    assert "excluded source-like suggestion sentinel" not in response.text
    assert "excluded diagnostic sentinel" not in response.text
    assert "owner_user_id" not in response.text
    assert "pass" not in response.text


def test_html_download_headers_and_content_security_policy(report_client) -> None:
    client, app, owner_id = report_client
    analysis_id = _insert_analysis(app, owner_id)

    response = client.get(_analysis_url(analysis_id, "html"))

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert response.headers["content-disposition"] == (
        f'attachment; filename="prooftest-analysis-{analysis_id}.html"'
    )
    assert response.headers["cache-control"] == "private, no-store"
    assert "Cookie" in response.headers["vary"].split(", ")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'none'" in response.headers["content-security-policy"]


def test_html_hides_foreign_owned_analysis(report_client) -> None:
    client, app, _owner_id = report_client
    runtime = app.state.auth_runtime
    with runtime.session_factory.begin() as db:
        other = User(oidc_issuer="https://issuer.example", oidc_subject="other-html-owner")
        db.add(other)
        db.flush()
        other_id = other.id
    analysis_id = _insert_analysis(app, other_id)

    response = client.get(_analysis_url(analysis_id, "html"))

    _assert_error(response, 404, "analysis_not_found")


@pytest.mark.parametrize("expired", [True, False], ids=["expired", "deleted"])
def test_html_hides_expired_or_deleted_analysis(report_client, expired: bool) -> None:
    client, app, owner_id = report_client
    analysis_id = _insert_analysis(
        app,
        owner_id,
        expires_at=datetime.now(UTC) - timedelta(seconds=1) if expired else None,
    )
    if not expired:
        with app.state.auth_runtime.session_factory.begin() as db:
            db.delete(db.get(Analysis, UUID(analysis_id.removeprefix("an_"))))

    response = client.get(_analysis_url(analysis_id, "html"))

    _assert_error(response, 404, "analysis_not_found")


def test_html_enforces_output_limit_during_rendering(report_client, monkeypatch) -> None:
    client, app, owner_id = report_client
    analysis_id = _insert_analysis(app, owner_id)
    monkeypatch.setattr("backend.api.reports.MAX_REPORT_BYTES", 64)

    response = client.get(_analysis_url(analysis_id, "html"))

    _assert_error(response, 413, "report_too_large")


def _inline_pdf_worker(code: str, *arguments: str):
    def build_command(output_path: Path, _max_bytes: int) -> list[str]:
        return [sys.executable, "-I", "-c", code, str(output_path), *arguments]

    return build_command


@pytest.fixture
def isolated_pdf_temp(tmp_path, monkeypatch):
    """Keep cleanup assertions independent of concurrently generated app reports."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))


def _pdf_temp_directories() -> set[Path]:
    return set(Path(tempfile.gettempdir()).glob("prooftest-pdf-*"))


def test_pdf_uses_bundled_vera_fonts_and_marks_unsupported_characters() -> None:
    with as_file(files("reportlab").joinpath("fonts/Vera.ttf")) as font_path:
        font = TTFont("ProofTestVeraTest", str(font_path))
        character_map = font.face.charToGlyph

    assert character_map.get(ord("A"), 0) != 0
    latin_character = chr(0x00E9)
    assert character_map.get(ord(latin_character), 0) != 0
    assert _safe_pdf_text(f"caf{latin_character}", character_map) == f"caf{latin_character}"
    complex_script = "".join(map(chr, (0x0C24, 0x0C32, 0x0C41, 0x0C17, 0x0C41)))
    assert _safe_pdf_text(complex_script, character_map) == "".join(
        f"[U+{ord(character):04X}]" for character in complex_script
    )
    assert "&lt;script&gt;" in _escaped_paragraph_text("<script>", character_map)
    assert "<script>" not in _escaped_paragraph_text("<script>", character_map)


def test_pdf_direct_generation_has_readable_document_structure_and_content() -> None:
    report = _sample_report()
    pdf = _build_pdf(report, 5 * 1024 * 1024)

    assert pdf.startswith(b"%PDF-")
    assert pdf.rstrip().endswith(b"%%EOF")
    assert b"/Type /Catalog" in pdf
    assert b"/Type /Pages" in pdf
    assert re.search(rb"/Type\s*/Page\b", pdf)
    assert b"/Font" in pdf
    assert b"/Title" in pdf and b"ProofTest AI Static Analysis Report" in pdf
    assert b"startxref" in pdf and b"trailer" in pdf
    assert b"<script>" not in pdf
    assert len(pdf) <= 5 * 1024 * 1024


def test_pdf_rendered_story_contains_required_report_fields(monkeypatch) -> None:
    import reportlab.platypus

    report = _sample_report()
    paragraph_inputs: list[str] = []
    original_paragraph = reportlab.platypus.Paragraph

    def capture_paragraph(text, *args, **kwargs):
        paragraph_inputs.append(text)
        return original_paragraph(text, *args, **kwargs)

    monkeypatch.setattr(reportlab.platypus, "Paragraph", capture_paragraph)

    _build_pdf(report, 5 * 1024 * 1024)

    rendered_text = "\n".join(paragraph_inputs)
    for expected in (
        "ProofTest AI",
        "Static Analysis Report",
        "Submitted code was not executed.",
        report.analysis_id,
        report.schema_version,
        report.generated_at.isoformat(),
        report.created_at.isoformat(),
        report.completed_at.isoformat(),
        report.filename,
        "Ruff status",
        "All retained findings are shown.",
        "Errors (0)",
        "Warnings (1)",
        "Informational (0)",
        report.findings[0].rule_id,
        report.findings[0].origin,
        report.findings[0].message,
        "src/sample.py:4:1",
        "·",
    ):
        assert expected in rendered_text


def test_pdf_groups_findings_in_stable_severity_order() -> None:
    base = _sample_report()
    error_finding = base.findings[0].model_copy(update={"severity": "error"})
    info_finding = base.findings[0].model_copy(update={"severity": "info"})
    grouped = _group_findings((info_finding, base.findings[0], error_finding))

    assert list(grouped) == ["error", "warning", "info"]
    assert len(grouped["error"]) == 1
    assert len(grouped["warning"]) == 1
    assert len(grouped["info"]) == 1


def test_pdf_includes_only_valid_relative_source_locations() -> None:
    finding = _sample_report().findings[0]

    assert _source_location(finding) == "src/sample.py:4:1"
    assert _source_location(finding.model_copy(update={"source_location": None})) == (
        "Location unavailable"
    )
    assert (
        _source_location(finding.model_copy(update={"source_location": "../outside.py:4:1"}))
        == "Location unavailable"
    )


def test_pdf_long_messages_paginate_without_overflow() -> None:
    base = _sample_report()
    findings = tuple(
        base.findings[0].model_copy(
            update={
                "title": f"Finding {index}",
                "message": (f"Long finding text {index} " * 24)[:500],
                "line_start": index + 1,
                "line_end": index + 1,
                "column_start": 1,
                "source_location": f"src/sample.py:{index + 1}:1",
            }
        )
        for index in range(100)
    )
    report = base.model_copy(update={"findings": findings})

    pdf = _build_pdf(report, 5 * 1024 * 1024)

    assert len(re.findall(rb"/Type\s*/Page\b", pdf)) > 1
    assert len(pdf) <= 5 * 1024 * 1024


def test_pdf_bounded_buffer_rejects_growth_before_write() -> None:
    output = _BoundedPDFBuffer(4)
    assert output.write(b"pdf") == 3
    with pytest.raises(ReportTooLarge):
        output.write(b"!!")


def test_pdf_escapes_hostile_strings_and_excludes_source() -> None:
    hostile = '<script onload="alert(1)">untrusted</script>'
    base = _sample_report()
    finding = base.findings[0].model_copy(
        update={
            "title": hostile,
            "rule_id": hostile,
            "origin": hostile,
            "message": hostile,
            "file_path": "src/sample.py",
            "source_location": "src/sample.py:4:1",
        }
    )
    report = base.model_copy(
        update={
            "analysis_id": hostile,
            "filename": hostile,
            "ruff_status": hostile,
            "findings": (finding,),
        }
    )

    pdf = _build_pdf(report, 5 * 1024 * 1024)

    assert b"/javascript" not in pdf.lower()
    assert b"/openaction" not in pdf.lower()
    assert b"/acroform" not in pdf.lower()
    assert b"/launch" not in pdf.lower()
    assert b"/uri" not in pdf.lower()
    assert b"source_text" not in pdf
    assert b"excluded source-like suggestion sentinel" not in pdf
    assert b"excluded diagnostic sentinel" not in pdf


@pytest.mark.usefixtures("isolated_pdf_temp")
def test_pdf_child_timeout_terminates_and_reaps_worker(monkeypatch) -> None:
    temp_directories_before = _pdf_temp_directories()
    original_popen = subprocess.Popen
    started_processes: list[subprocess.Popen] = []

    def track_process(*args, **kwargs):
        process = original_popen(*args, **kwargs)
        started_processes.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", track_process)

    with pytest.raises(PDFGenerationTimeout) as error:
        _run_supervised_worker(
            "{}",
            max_bytes=1024,
            timeout_seconds=0.3,
            worker_command_builder=_inline_pdf_worker("import time; time.sleep(30)"),
        )

    assert error.value.process_id is not None
    assert len(started_processes) == 1
    assert started_processes[0].poll() is not None
    started_processes[0].wait(timeout=0)
    assert _pdf_temp_directories() == temp_directories_before
    monkeypatch.undo()
    assert _run_supervised_worker(
        "{}",
        max_bytes=1024,
        timeout_seconds=3.0,
        worker_command_builder=_inline_pdf_worker(
            "import pathlib,sys; pathlib.Path(sys.argv[1]).write_bytes(b'%PDF-test\\n%%EOF')"
        ),
    ).startswith(b"%PDF-")


@pytest.mark.usefixtures("isolated_pdf_temp")
def test_pdf_worker_success_cleans_up_temporary_directory() -> None:
    temp_directories_before = _pdf_temp_directories()

    result = _run_supervised_worker(
        "{}",
        max_bytes=1024,
        timeout_seconds=3.0,
        worker_command_builder=_inline_pdf_worker(
            "import pathlib,sys; pathlib.Path(sys.argv[1]).write_bytes(b'%PDF-test\\n%%EOF')"
        ),
    )

    assert result.startswith(b"%PDF-") and result.rstrip().endswith(b"%%EOF")
    assert _pdf_temp_directories() == temp_directories_before


@pytest.mark.usefixtures("isolated_pdf_temp")
def test_pdf_child_failure_is_reported_and_reaped() -> None:
    temp_directories_before = _pdf_temp_directories()

    with pytest.raises(PDFGenerationError):
        _run_supervised_worker(
            "{}",
            max_bytes=1024,
            timeout_seconds=3.0,
            worker_command_builder=_inline_pdf_worker("raise SystemExit(11)"),
        )

    assert _pdf_temp_directories() == temp_directories_before
    assert _run_supervised_worker(
        "{}",
        max_bytes=1024,
        timeout_seconds=3.0,
        worker_command_builder=_inline_pdf_worker(
            "import pathlib,sys; pathlib.Path(sys.argv[1]).write_bytes(b'%PDF-test\\n%%EOF')"
        ),
    ).startswith(b"%PDF-")


@pytest.mark.usefixtures("isolated_pdf_temp")
def test_pdf_worker_receives_minimal_environment_and_parent_is_unchanged(monkeypatch) -> None:
    sentinel_name = "PROOFTEST_PDF_PARENT_SECRET_SENTINEL"
    monkeypatch.setenv(sentinel_name, "synthetic-secret-sentinel")
    parent_environment = os.environ.copy()
    temp_directories_before = _pdf_temp_directories()
    code = (
        "import os,sys; "
        f"sys.exit(13) if {sentinel_name!r} in os.environ else "
        "open(sys.argv[1], 'wb').write(b'%PDF-test\\n%%EOF')"
    )

    result = _run_supervised_worker(
        "{}",
        max_bytes=1024,
        timeout_seconds=3.0,
        worker_command_builder=_inline_pdf_worker(code),
    )

    assert result.startswith(b"%PDF-") and result.rstrip().endswith(b"%%EOF")
    assert os.environ.copy() == parent_environment
    assert _pdf_temp_directories() == temp_directories_before


def test_pdf_worker_environment_is_platform_appropriate(tmp_path) -> None:
    environment = _worker_environment(str(tmp_path))

    if os.name == "nt":
        assert set(environment) <= {"SYSTEMROOT", "WINDIR", "TEMP", "TMP"}
        assert environment["TEMP"] == str(tmp_path)
        assert environment["TMP"] == str(tmp_path)
        assert "SYSTEMROOT" in environment or "WINDIR" in environment
    else:
        assert environment == {"TMPDIR": str(tmp_path)}
    assert "PATH" not in environment
    assert "PYTHONPATH" not in environment


def test_pdf_worker_windows_spawn_environment_is_explicit_and_minimal(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    monkeypatch.setenv("WINDIR", r"C:\Windows")
    monkeypatch.setenv("PROOFTEST_PDF_SECRET_SENTINEL", "synthetic-only")

    environment = _worker_environment(str(tmp_path), platform_name="nt")

    assert environment == {
        "SYSTEMROOT": r"C:\Windows",
        "WINDIR": r"C:\Windows",
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
    }
    assert "PROOFTEST_PDF_SECRET_SENTINEL" not in environment


def test_pdf_worker_concurrency_limit_and_permit_release(monkeypatch) -> None:
    started_events = (threading.Event(), threading.Event())
    release_workers = threading.Event()
    process_lock = threading.Lock()
    process_count = 0

    class ControlledProcess:
        def __init__(self, arguments: list[str], **_kwargs) -> None:
            nonlocal process_count
            self.args = arguments
            self.returncode: int | None = None
            with process_lock:
                self.started = started_events[process_count]
                process_count += 1

        def communicate(self, _input: bytes, timeout: float | None = None) -> tuple[bytes, bytes]:
            self.started.set()
            if not release_workers.wait(timeout):
                raise subprocess.TimeoutExpired(self.args, timeout)
            Path(self.args[-1]).write_bytes(b"%PDF-test\\n%%EOF")
            self.returncode = 0
            return b"", b""

        def poll(self) -> int | None:
            return self.returncode

        def wait(self, timeout: float | None = None) -> int:
            if self.returncode is None and not release_workers.wait(timeout):
                raise subprocess.TimeoutExpired(self.args, timeout)
            return self.returncode or 0

        def terminate(self) -> None:
            self.returncode = -1

        def kill(self) -> None:
            self.returncode = -9

    def command_builder(output_path: Path, _max_bytes: int) -> list[str]:
        return ["controlled-worker", str(output_path)]

    monkeypatch.setattr(subprocess, "Popen", ControlledProcess)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(
                _run_supervised_worker,
                "{}",
                max_bytes=1024,
                timeout_seconds=8.0,
                worker_command_builder=command_builder,
            )
            second = pool.submit(
                _run_supervised_worker,
                "{}",
                max_bytes=1024,
                timeout_seconds=8.0,
                worker_command_builder=command_builder,
            )
            assert started_events[0].wait(3.0)
            assert started_events[1].wait(3.0)
            with pytest.raises(PDFGenerationTimeout) as timeout:
                _run_supervised_worker(
                    "{}",
                    max_bytes=1024,
                    timeout_seconds=0.1,
                    worker_command_builder=command_builder,
                )
            assert timeout.value.process_id is None
            release_workers.set()
            assert first.result().startswith(b"%PDF-")
            assert second.result().startswith(b"%PDF-")
    finally:
        release_workers.set()
        monkeypatch.undo()

    assert _run_supervised_worker(
        "{}",
        max_bytes=1024,
        timeout_seconds=3.0,
        worker_command_builder=_inline_pdf_worker(
            "import pathlib,sys; pathlib.Path(sys.argv[1]).write_bytes(b'%PDF-test\\n%%EOF')"
        ),
    ).startswith(b"%PDF-")


@pytest.mark.usefixtures("isolated_pdf_temp")
def test_pdf_worker_is_terminated_when_parent_is_cancelled(monkeypatch) -> None:
    temp_directories_before = _pdf_temp_directories()
    original_communicate = subprocess.Popen.communicate
    interrupted_processes: list[subprocess.Popen] = []
    interrupt_once = True

    def cancel_after_start(process, *args, **kwargs):
        nonlocal interrupt_once
        if interrupt_once and process.args[0] == sys.executable:
            interrupt_once = False
            interrupted_processes.append(process)
            raise KeyboardInterrupt
        return original_communicate(process, *args, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "communicate", cancel_after_start)
    with pytest.raises(KeyboardInterrupt):
        _run_supervised_worker(
            "{}",
            max_bytes=1024,
            timeout_seconds=3.0,
            worker_command_builder=_inline_pdf_worker("import time; time.sleep(30)"),
        )

    assert interrupted_processes
    assert all(process.poll() is not None for process in interrupted_processes)
    for process in interrupted_processes:
        process.wait(timeout=0)
    assert _pdf_temp_directories() == temp_directories_before
    assert _run_supervised_worker(
        "{}",
        max_bytes=1024,
        timeout_seconds=3.0,
        worker_command_builder=_inline_pdf_worker(
            "import pathlib,sys; pathlib.Path(sys.argv[1]).write_bytes(b'%PDF-test\\n%%EOF')"
        ),
    ).startswith(b"%PDF-")


def test_pdf_download_route_and_headers(report_client) -> None:
    client, app, owner_id = report_client
    analysis_id = _insert_analysis(app, owner_id)

    response = client.get(_analysis_url(analysis_id, "pdf"))

    assert response.status_code == 200
    assert response.content.startswith(b"%PDF-")
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"] == (
        f'attachment; filename="prooftest-analysis-{analysis_id}.pdf"'
    )
    assert response.headers["cache-control"] == "private, no-store"
    assert "Cookie" in response.headers["vary"].split(", ")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert b"source-like suggestion sentinel" not in response.content
    assert b"excluded diagnostic sentinel" not in response.content
    assert b"owner_user_id" not in response.content


def test_pdf_report_requires_authentication(report_client) -> None:
    client, _app, owner_id = report_client
    analysis_id = _insert_analysis(_app, owner_id)
    client.cookies.clear()

    response = client.get(_analysis_url(analysis_id, "pdf"))

    _assert_error(response, 401, "unauthenticated")


def test_pdf_route_hides_foreign_owned_analysis(report_client) -> None:
    client, app, _owner_id = report_client
    runtime = app.state.auth_runtime
    with runtime.session_factory.begin() as db:
        other = User(oidc_issuer="https://issuer.example", oidc_subject="other-pdf-owner")
        db.add(other)
        db.flush()
        other_id = other.id
    analysis_id = _insert_analysis(app, other_id)

    response = client.get(_analysis_url(analysis_id, "pdf"))

    _assert_error(response, 404, "analysis_not_found")


@pytest.mark.parametrize("expired", [True, False], ids=["expired", "deleted"])
def test_pdf_route_hides_expired_or_deleted_analysis(report_client, expired: bool) -> None:
    client, app, owner_id = report_client
    analysis_id = _insert_analysis(
        app,
        owner_id,
        expires_at=datetime.now(UTC) - timedelta(seconds=1) if expired else None,
    )
    if not expired:
        with app.state.auth_runtime.session_factory.begin() as db:
            db.delete(db.get(Analysis, UUID(analysis_id.removeprefix("an_"))))

    response = client.get(_analysis_url(analysis_id, "pdf"))

    _assert_error(response, 404, "analysis_not_found")


def test_pdf_output_limit_returns_standard_error(report_client, monkeypatch) -> None:
    client, app, owner_id = report_client
    analysis_id = _insert_analysis(app, owner_id)
    monkeypatch.setattr("backend.api.reports.MAX_REPORT_BYTES", 64)

    response = client.get(_analysis_url(analysis_id, "pdf"))

    _assert_error(response, 413, "report_too_large")


def test_pdf_worker_import_keeps_orm_out_of_cold_start():
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import backend.reports.pdf_worker; "
            "assert 'sqlalchemy' not in sys.modules; "
            "from backend.reports.pdf_export import PDF_GENERATION_TIMEOUT_SECONDS as deadline; "
            "assert 10 <= deadline <= 20",
        ],
        check=True,
        timeout=30,
    )
