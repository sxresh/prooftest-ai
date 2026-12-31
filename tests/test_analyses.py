"""API and persistence tests for authenticated synchronous analysis."""

from __future__ import annotations

import asyncio
import base64
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from threading import Event
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import DateTime, create_engine, func, literal, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import StaticPool

from backend.analysis_engine import AnalysisResult, AnalysisWorkerError, Finding, RuffStatus
from backend.api.analyses import MAX_REQUEST_BODY_BYTES, AnalysisBodyLimitMiddleware, _utc_timestamp
from backend.api.app import create_app
from backend.api.dependencies import SESSION_COOKIE_NAME
from backend.core.config import MAX_RETENTION_CLEANUP_BATCH_SIZE, Settings
from backend.persistence.analyses import (
    PROCESSING_LEASE_SECONDS,
    ActiveAnalysisExists,
    AnalysisClaimUnavailable,
    AnalysisQuotaExceeded,
    AnalysisRepository,
)
from backend.persistence.models import AIUsageCall, Analysis, Base, Suggestion, User
from backend.persistence.models import Finding as FindingRecord
from backend.persistence.models import Session as SessionRecord
from backend.persistence.retention import AuthenticationRetentionRepository
from backend.security.tokens import CSRFKeyRing

ORIGIN = "https://app.example.test"
TEST_FERNET_KEY = base64.urlsafe_b64encode(b"f" * 32)
SETTINGS = Settings(
    database_url="sqlite+pysqlite:///:memory:",
    google_oidc_client_id="analysis-test-client",
    google_oidc_client_secret="analysis-test-secret",
    google_oidc_redirect_uri=f"{ORIGIN}/auth/callback",
    frontend_origins=(ORIGIN,),
    pkce_encryption_keys=(TEST_FERNET_KEY,),
    csrf_key_ring=CSRFKeyRing("active", {"active": b"a" * 32}, {}),
)


@pytest.mark.parametrize(
    "batch_size",
    [0, -1, MAX_RETENTION_CLEANUP_BATCH_SIZE + 1, True, 1.5],
)
@pytest.mark.parametrize(
    "cleanup_method",
    [
        "delete_expired_analyses",
        "delete_expired_ai_usage_calls",
        "delete_expired_sessions",
        "delete_expired_oidc_transactions",
    ],
)
def test_retention_cleanup_rejects_invalid_batch_size_before_database_access(
    batch_size: object, cleanup_method: str
) -> None:
    repository_type = (
        AuthenticationRetentionRepository
        if cleanup_method in {"delete_expired_sessions", "delete_expired_oidc_transactions"}
        else AnalysisRepository
    )
    repository = repository_type(None)  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="Retention cleanup batch size"):
        getattr(repository, cleanup_method)(batch_size)


@pytest.fixture
def analysis_client():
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
            user = User(oidc_issuer="https://issuer.example", oidc_subject="analysis-user")
            db.add(user)
            db.flush()
            user_id = user.id
        credentials = runtime.sessions.create_session(user_id)
        client.cookies.set(
            SESSION_COOKIE_NAME,
            credentials.session_token,
            domain="app.example.test",
            path="/",
        )
        yield client, app, user_id
    engine.dispose()


def _valid_result() -> AnalysisResult:
    finding = Finding(
        rule_id="AST100",
        title="Function has no docstring",
        description="Add a short docstring.",
        severity="info",
        line_number=1,
        column_number=1,
        source_location="sample.py:1:1",
        origin="python_ast",
    )
    return AnalysisResult("sample.py", (finding,), RuffStatus.COMPLETED)


def test_utc_timestamp_attaches_utc_to_naive_datetime() -> None:
    value = datetime(2026, 1, 2, 3, 4, 5)

    normalized = _utc_timestamp(value)

    assert normalized == value.replace(tzinfo=UTC)
    assert normalized.utcoffset() == timedelta(0)


def test_utc_timestamp_preserves_utc_aware_datetime() -> None:
    value = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

    normalized = _utc_timestamp(value)

    assert normalized == value
    assert normalized.utcoffset() == timedelta(0)


def test_utc_timestamp_converts_plus_0530_datetime() -> None:
    value = datetime(2026, 1, 2, 8, 34, 5, tzinfo=timezone(timedelta(hours=5, minutes=30)))

    normalized = _utc_timestamp(value)

    assert normalized == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert normalized.utcoffset() == timedelta(0)


def test_utc_timestamp_normalizes_equivalent_instants_to_same_value() -> None:
    local_value = datetime(2026, 1, 2, 8, 34, 5, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    utc_value = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

    assert _utc_timestamp(local_value) == _utc_timestamp(utc_value)


def _completed_attempt(owner_user_id: UUID, created_at: datetime) -> Analysis:
    return Analysis(
        owner_user_id=owner_user_id,
        status="completed",
        source_kind="text",
        source_name="sample.py",
        include_ai_explanation=False,
        created_at=created_at,
        lease_expires_at=None,
        finished_at=created_at,
        retention_expires_at=created_at + timedelta(days=30),
        ruff_status="completed",
        ai_status="not_requested",
    )


def _analysis_security_headers(
    client: TestClient,
    *,
    origin: str | None = ORIGIN,
    include_csrf: bool = True,
) -> dict[str, str]:
    headers: dict[str, str] = {}
    if origin is not None:
        headers["Origin"] = origin
    if include_csrf:
        csrf_response = client.get("/auth/csrf", headers={"Origin": ORIGIN})
        if csrf_response.status_code == 200:
            headers["X-CSRF-Token"] = csrf_response.json()["csrf_token"]
    return headers


def _post(client: TestClient, payload: object | None = None, **kwargs):
    supplied_headers = dict(kwargs.pop("headers", {}))
    include_security = kwargs.pop("include_security", True)
    headers = _analysis_security_headers(client) if include_security else {}
    headers.update(supplied_headers)
    if headers:
        kwargs["headers"] = headers
    return client.post(
        "/api/v1/analyses",
        json=payload
        if payload is not None
        else {
            "source": {"kind": "text", "filename": "sample.py", "source_text": "pass\n"},
            "include_ai_explanation": False,
        },
        **kwargs,
    )


def _analysis_attempt_count(app, user_id: UUID) -> int:
    with app.state.auth_runtime.session_factory() as db:
        return db.scalar(select(func.count(Analysis.id)).where(Analysis.owner_user_id == user_id))


def _delete_analysis(client: TestClient, path: str, *, origin: str | None = ORIGIN):
    headers: dict[str, str] = {}
    if origin is not None:
        headers["Origin"] = origin
    csrf_response = client.get("/auth/csrf", headers={"Origin": ORIGIN})
    if csrf_response.status_code == 200:
        headers["X-CSRF-Token"] = csrf_response.json()["csrf_token"]
    return client.delete(path, headers=headers)


def _assert_error(response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "request_id"}
    assert body["error"]["code"] == code
    assert UUID(body["error"]["request_id"].removeprefix("req_"))


def test_analysis_persists_completed_result_and_findings_atomically(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, app, user_id = analysis_client
    monkeypatch.setattr("backend.api.analyses.analyze_source", lambda *_args: _valid_result())

    response = _post(client)

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "completed"
    assert body["filename"] == "sample.py"
    assert body["findings"][0]["message"] == "Add a short docstring."
    assert body["findings"][0]["finding_id"].startswith("fd_")
    assert body["analysis_id"].startswith("an_")
    with app.state.auth_runtime.session_factory() as db:
        analysis = db.scalar(select(Analysis).where(Analysis.owner_user_id == user_id))
        findings = db.scalars(
            select(FindingRecord).where(FindingRecord.analysis_id == analysis.id)
        ).all()
        assert analysis.status == "completed"
        assert analysis.source_name == "sample.py"
        assert analysis.ai_status == "not_requested"
        assert len(findings) == 1
        assert "pass" not in repr(analysis) + repr(findings)


def test_syntax_error_is_a_successful_completed_analysis(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, app, _user_id = analysis_client
    syntax = Finding(
        "PY-SYNTAX",
        "Invalid Python syntax",
        "Syntax error: invalid syntax",
        "error",
        1,
        1,
        "sample.py:1:1",
        "python_ast",
    )
    monkeypatch.setattr(
        "backend.api.analyses.analyze_source",
        lambda *_args: AnalysisResult("sample.py", (syntax,), RuffStatus.SKIPPED_SYNTAX_ERROR),
    )

    response = _post(client)

    assert response.status_code == 201
    assert response.json()["findings"][0]["rule_id"] == "PY-SYNTAX"
    assert response.json()["ruff_status"] == "skipped_syntax_error"


def test_ai_opt_in_is_unavailable_without_provider_call(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _app, _user_id = analysis_client
    monkeypatch.setattr("backend.api.analyses.analyze_source", lambda *_args: _valid_result())
    response = _post(
        client,
        {
            "source": {"kind": "text", "filename": "sample.py", "source_text": "pass\n"},
            "include_ai_explanation": True,
        },
    )

    assert response.status_code == 201
    assert response.json()["ai_assistance"] == {"status": "unavailable", "code": "ai_not_enabled"}
    assert response.json()["suggestions"] == []


def test_analysis_json_preflight_allows_only_configured_origin_and_content_type(
    analysis_client,
) -> None:
    client, _app, _user_id = analysis_client

    allowed = client.options(
        "/api/v1/analyses",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,x-csrf-token",
        },
    )
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == ORIGIN
    assert allowed.headers["access-control-allow-credentials"] == "true"
    assert "content-type" in allowed.headers["access-control-allow-headers"].casefold()
    assert "x-csrf-token" in allowed.headers["access-control-allow-headers"].casefold()


def test_authentication_is_required_before_json_validation(analysis_client) -> None:
    client, _app, _user_id = analysis_client
    client.cookies.clear()

    response = client.post(
        "/api/v1/analyses", content=b"not-json", headers={"Content-Type": "application/json"}
    )

    _assert_error(response, 401, "unauthenticated")


@pytest.mark.parametrize(
    ("origin", "csrf_token", "error_code"),
    [
        (None, "valid", "origin_not_allowed"),
        ("https://untrusted.example", "valid", "origin_not_allowed"),
        (ORIGIN, None, "csrf_invalid"),
        (ORIGIN, "invalid-proof", "csrf_invalid"),
    ],
)
def test_analysis_rejects_invalid_origin_or_csrf_before_admission(
    analysis_client, origin, csrf_token, error_code
) -> None:
    client, app, user_id = analysis_client
    current_csrf = client.get("/auth/csrf", headers={"Origin": ORIGIN}).json()["csrf_token"]
    headers = _analysis_security_headers(client, origin=None, include_csrf=False)
    if origin is not None:
        headers["Origin"] = origin
    if csrf_token == "valid":
        headers["X-CSRF-Token"] = current_csrf
    elif csrf_token is not None:
        headers["X-CSRF-Token"] = csrf_token

    response = _post(client, include_security=False, headers=headers)

    _assert_error(response, 403, error_code)
    assert _analysis_attempt_count(app, user_id) == 0


def test_analysis_rejects_csrf_token_from_another_session_before_admission(analysis_client) -> None:
    client, app, user_id = analysis_client
    other_session = app.state.auth_runtime.sessions.create_session(user_id)

    response = _post(
        client,
        include_security=False,
        headers={"Origin": ORIGIN, "X-CSRF-Token": other_session.csrf_token},
    )

    _assert_error(response, 403, "csrf_invalid")
    assert _analysis_attempt_count(app, user_id) == 0


def test_malformed_json_returns_safe_400(analysis_client) -> None:
    client, _app, _user_id = analysis_client

    response = client.post(
        "/api/v1/analyses",
        content=b"{",
        headers={"Content-Type": "application/json", **_analysis_security_headers(client)},
    )

    _assert_error(response, 400, "invalid_request")


def test_expired_api_operation_budget_returns_safe_503(
    analysis_client, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    client, app, user_id = analysis_client
    monkeypatch.setattr("backend.api.analyses.API_OPERATION_TIMEOUT_SECONDS", 0.0)

    response = _post(client)

    _assert_error(response, 503, "analysis_unavailable")
    assert "analysis_503 event=analysis_unavailable" in caplog.text
    assert "exception_class=TimeoutError" in caplog.text
    assert "stage=api_operation_deadline" in caplog.text
    assert response.json()["error"]["request_id"] in caplog.text
    with app.state.auth_runtime.session_factory() as db:
        assert db.scalar(select(Analysis.id).where(Analysis.owner_user_id == user_id)) is None


def test_asgi_operation_deadline_returns_safe_503(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr("backend.api.analyses.API_OPERATION_TIMEOUT_SECONDS", 0.05)
    messages = []

    async def slow_app(_scope, _receive, _send):
        await asyncio.sleep(1)

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/analyses",
        "headers": [],
    }

    asyncio.run(AnalysisBodyLimitMiddleware(slow_app)(scope, receive, send))

    assert messages[0]["status"] == 503
    assert b"analysis_unavailable" in messages[-1]["body"]
    assert "analysis_503 event=analysis_unavailable" in caplog.text
    assert "exception_class=TimeoutError" in caplog.text
    assert "stage=api_operation_deadline" in caplog.text


def test_invalid_request_returns_safe_422(analysis_client) -> None:
    client, _app, _user_id = analysis_client

    response = _post(
        client, {"source": {"kind": "text", "filename": "../unsafe.py", "source_text": ""}}
    )

    _assert_error(response, 422, "invalid_input")


def test_invalid_unicode_surrogate_returns_safe_422(analysis_client) -> None:
    client, _app, _user_id = analysis_client

    response = client.post(
        "/api/v1/analyses",
        content=b'{"source":{"kind":"text","filename":"sample.py","source_text":"\\ud800"}}',
        headers={"Content-Type": "application/json", **_analysis_security_headers(client)},
    )

    _assert_error(response, 422, "invalid_input")


def test_body_limit_rejects_after_authentication_and_counts_oversized_attempt(
    analysis_client,
) -> None:
    client, app, user_id = analysis_client
    client.cookies.clear()

    response = client.post(
        "/api/v1/analyses",
        content=b" " * (MAX_REQUEST_BODY_BYTES + 1),
        headers={"Content-Type": "application/json", **_analysis_security_headers(client)},
    )

    _assert_error(response, 401, "unauthenticated")
    with app.state.auth_runtime.session_factory() as db:
        assert db.scalar(select(Analysis.id).where(Analysis.owner_user_id == user_id)) is None

    credentials = app.state.auth_runtime.sessions.create_session(user_id)
    client.cookies.set(
        SESSION_COOKIE_NAME,
        credentials.session_token,
        domain="app.example.test",
        path="/",
    )
    response = client.post(
        "/api/v1/analyses",
        content=b" " * (MAX_REQUEST_BODY_BYTES + 1),
        headers={"Content-Type": "application/json", **_analysis_security_headers(client)},
    )
    _assert_error(response, 413, "request_too_large")
    with app.state.auth_runtime.session_factory() as db:
        attempt = db.scalar(select(Analysis).where(Analysis.owner_user_id == user_id))
        assert attempt is not None
        assert attempt.status == "failed"
        assert attempt.error_code == "request_too_large"
        assert attempt.source_name is None
        assert attempt.retention_expires_at - attempt.finished_at == timedelta(hours=24)


def test_source_limit_returns_413(analysis_client) -> None:
    client, _app, _user_id = analysis_client
    response = _post(
        client,
        {
            "source": {
                "kind": "text",
                "filename": "sample.py",
                "source_text": "x" * (2 * 1024 * 1024 + 1),
            }
        },
    )

    _assert_error(response, 413, "request_too_large")


def test_existing_active_claim_returns_409(analysis_client) -> None:
    client, app, user_id = analysis_client
    repository = AnalysisRepository(app.state.auth_runtime.session_factory)
    repository.create_claim(user_id, False, time.monotonic() + 20)

    response = _post(client)

    _assert_error(response, 409, "analysis_already_active")


def test_analysis_failure_retains_failed_attempt(
    analysis_client, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    client, app, user_id = analysis_client

    def fail_analysis(*_args):
        raise AnalysisWorkerError("ast_timeout", "private exception detail")

    monkeypatch.setattr("backend.api.analyses.analyze_source", fail_analysis)
    source_marker = "private-submitted-source-marker"
    response = _post(
        client,
        {
            "source": {
                "kind": "text",
                "filename": "safe.py",
                "source_text": f"value = '{source_marker}'\n",
            },
            "include_ai_explanation": False,
        },
    )

    _assert_error(response, 503, "analysis_unavailable")
    assert "analysis_503 event=analysis_unavailable" in caplog.text
    assert "exception_class=AnalysisWorkerError" in caplog.text
    assert "stage=analysis_execution" in caplog.text
    assert response.json()["error"]["request_id"] in caplog.text
    assert "private exception detail" not in caplog.text
    assert source_marker not in caplog.text
    with app.state.auth_runtime.session_factory() as db:
        attempt = db.scalar(select(Analysis).where(Analysis.owner_user_id == user_id))
        assert attempt is not None
        assert attempt.status == "failed"
        assert attempt.error_code == "analysis_unavailable"
        assert attempt.retention_expires_at - attempt.finished_at == timedelta(hours=24)


def test_max_findings_and_long_ascii_filename_return_success(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _app, _user_id = analysis_client
    filename = f"{'a' * 509}.py"
    findings = tuple(
        Finding(
            rule_id="F401",
            title="Unused import",
            description="A" * 400,
            severity="warning",
            line_number=index + 1,
            column_number=1,
            source_location=f"{filename}:{index + 1}:1",
            origin="ruff",
        )
        for index in range(100)
    )
    monkeypatch.setattr(
        "backend.api.analyses.analyze_source",
        lambda *_args: AnalysisResult(filename, findings, RuffStatus.COMPLETED),
    )

    response = _post(
        client,
        {
            "source": {"kind": "text", "filename": filename, "source_text": "pass\n"},
            "include_ai_explanation": False,
        },
    )

    assert response.status_code == 201
    assert len(response.json()["findings"]) == 100


def test_empty_findings_and_suggestions_return_success(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _app, _user_id = analysis_client
    monkeypatch.setattr(
        "backend.api.analyses.analyze_source",
        lambda *_args: AnalysisResult("sample.py", (), RuffStatus.COMPLETED),
    )

    response = _post(client)

    assert response.status_code == 201
    assert response.json()["findings"] == []
    assert response.json()["suggestions"] == []


def test_multibyte_max_filename_and_findings_report_response_size_validation_safely(
    analysis_client, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    client, _app, _user_id = analysis_client
    filename = f"{'😀' * 509}.py"
    findings = tuple(
        Finding(
            rule_id="F401",
            title="Unused import",
            description="Synthetic diagnostic.",
            severity="warning",
            line_number=index + 1,
            column_number=1,
            source_location=f"{filename}:{index + 1}:1",
            origin="ruff",
        )
        for index in range(100)
    )
    monkeypatch.setattr(
        "backend.api.analyses.analyze_source",
        lambda *_args: AnalysisResult(filename, findings, RuffStatus.COMPLETED),
    )

    response = _post(
        client,
        {
            "source": {"kind": "text", "filename": filename, "source_text": "pass\n"},
            "include_ai_explanation": False,
        },
    )

    _assert_error(response, 503, "analysis_unavailable")
    assert "model_class=AnalysisResponse" in caplog.text
    assert "loc=$model" in caplog.text
    assert "validation_error_type=value_error" in caplog.text
    assert "stage=analysis_persistence" in caplog.text
    assert response.json()["error"]["request_id"] in caplog.text
    assert filename not in caplog.text
    assert "input=" not in caplog.text


def test_response_validation_error_logs_allowlisted_finding_location(
    analysis_client, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    client, _app, _user_id = analysis_client
    source_marker = "private-source-marker"
    invalid_finding = Finding(
        "AST100",
        source_marker * 10,
        "Synthetic diagnostic.",
        "info",
        1,
        1,
        "safe.py:1:1",
        "python_ast",
    )
    monkeypatch.setattr(
        "backend.api.analyses.analyze_source",
        lambda *_args: AnalysisResult("safe.py", (invalid_finding,), RuffStatus.COMPLETED),
    )

    response = _post(client)

    _assert_error(response, 503, "analysis_unavailable")
    assert "model_class=FindingResponse" in caplog.text
    assert "loc=title" in caplog.text
    assert "validation_error_type=string_too_long" in caplog.text
    assert source_marker not in caplog.text


def test_database_failure_returns_safe_503(
    analysis_client, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    client, _app, _user_id = analysis_client

    def fail_claim(*_args, **_kwargs):
        raise SQLAlchemyError("sensitive database detail")

    monkeypatch.setattr(AnalysisRepository, "admit_attempt", fail_claim)
    response = _post(client)

    _assert_error(response, 503, "analysis_unavailable")
    assert "sensitive database detail" not in response.text
    assert "exception_class=SQLAlchemyError" in caplog.text
    assert "stage=analysis_admission" in caplog.text
    assert response.json()["error"]["request_id"] in caplog.text
    assert "sensitive database detail" not in caplog.text


def test_csrf_verifier_failure_logs_only_safe_diagnostic_metadata(
    analysis_client, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    client, app, _user_id = analysis_client
    caplog.set_level(logging.WARNING, logger="backend.api.analyses")
    secret_marker = "private-csrf-backend-detail"

    def fail_verification(*_args):
        raise RuntimeError(secret_marker)

    monkeypatch.setattr(app.state.auth_runtime.csrf, "verify", fail_verification)
    response = _post(client)

    _assert_error(response, 503, "analysis_unavailable")
    assert "exception_class=RuntimeError" in caplog.text
    assert "stage=csrf_verification" in caplog.text
    assert response.json()["error"]["request_id"] in caplog.text
    assert secret_marker not in caplog.text


def test_same_owner_claims_are_serialized_and_expired_claim_can_be_reclaimed(
    analysis_client,
) -> None:
    _client, app, user_id = analysis_client
    repository = AnalysisRepository(app.state.auth_runtime.session_factory)
    first = repository.create_claim(user_id, False, time.monotonic() + 20)
    assert first.lease_expires_at - first.created_at == timedelta(seconds=20)
    assert PROCESSING_LEASE_SECONDS == 20

    with pytest.raises(ActiveAnalysisExists):
        repository.create_claim(user_id, False, time.monotonic() + 20)

    with app.state.auth_runtime.session_factory.begin() as db:
        record = db.get(Analysis, first.id)
        record.lease_expires_at = datetime.now(UTC).replace(year=2020)

    replacement = repository.create_claim(user_id, False, time.monotonic() + 20)
    assert replacement.id != first.id


def test_completion_after_expiry_is_rejected_without_findings(analysis_client) -> None:
    _client, app, user_id = analysis_client
    repository = AnalysisRepository(app.state.auth_runtime.session_factory)
    claim = repository.create_claim(user_id, False, time.monotonic() + 20)
    with app.state.auth_runtime.session_factory.begin() as db:
        db.get(Analysis, claim.id).lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)

    with pytest.raises(AnalysisClaimUnavailable):
        repository.complete_claim(
            analysis_id=claim.id,
            owner_user_id=user_id,
            source_name="sample.py",
            result=_valid_result(),
            response_builder=lambda _analysis, _findings: "unused",
        )

    with app.state.auth_runtime.session_factory() as db:
        assert db.scalar(select(FindingRecord.id)) is None
        assert db.get(Analysis, claim.id).status == "processing"


def test_old_worker_cannot_complete_after_claim_reclamation(analysis_client) -> None:
    _client, app, user_id = analysis_client
    repository = AnalysisRepository(app.state.auth_runtime.session_factory)
    old_claim = repository.create_claim(user_id, False, time.monotonic() + 20)
    with app.state.auth_runtime.session_factory.begin() as db:
        db.get(Analysis, old_claim.id).lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    new_claim = repository.create_claim(user_id, False, time.monotonic() + 20)

    with pytest.raises(AnalysisClaimUnavailable):
        repository.complete_claim(
            analysis_id=old_claim.id,
            owner_user_id=user_id,
            source_name="sample.py",
            result=_valid_result(),
            response_builder=lambda _analysis, _findings: "unused",
        )

    with app.state.auth_runtime.session_factory() as db:
        assert db.get(Analysis, old_claim.id) is None
        assert db.get(Analysis, new_claim.id).status == "processing"
        assert db.scalar(select(FindingRecord.id)) is None


def test_duplicate_completion_does_not_duplicate_findings(analysis_client) -> None:
    _client, app, user_id = analysis_client
    repository = AnalysisRepository(app.state.auth_runtime.session_factory)
    claim = repository.create_claim(user_id, False, time.monotonic() + 20)
    complete = {
        "analysis_id": claim.id,
        "owner_user_id": user_id,
        "source_name": "sample.py",
        "result": _valid_result(),
        "response_builder": lambda analysis, _findings: analysis.status,
    }

    assert repository.complete_claim(**complete) == "completed"
    with pytest.raises(AnalysisClaimUnavailable):
        repository.complete_claim(**complete)
    with app.state.auth_runtime.session_factory() as db:
        assert len(db.scalars(select(FindingRecord)).all()) == 1


def test_finding_insert_failure_rolls_back_claim_completion(analysis_client) -> None:
    _client, app, user_id = analysis_client
    repository = AnalysisRepository(app.state.auth_runtime.session_factory)
    claim = repository.create_claim(user_id, False, time.monotonic() + 20)
    invalid = Finding(
        "AST100", "Invalid", "Invalid provenance.", "error", 1, 1, "sample.py:1:1", "invalid"
    )

    with pytest.raises(SQLAlchemyError):
        repository.complete_claim(
            analysis_id=claim.id,
            owner_user_id=user_id,
            source_name="sample.py",
            result=AnalysisResult("sample.py", (invalid,), RuffStatus.COMPLETED),
            response_builder=lambda _analysis, _findings: "unused",
        )

    with app.state.auth_runtime.session_factory() as db:
        assert db.get(Analysis, claim.id).status == "processing"
        assert db.scalar(select(FindingRecord.id)) is None
    repository.remove_claim(claim.id, user_id)


def test_commit_started_before_deadline_is_awaited_and_returns_201(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, app, _user_id = analysis_client
    commit_started = Event()
    commit_time: list[float] = []
    monkeypatch.setattr("backend.api.analyses.API_OPERATION_TIMEOUT_SECONDS", 0.8)

    @contextmanager
    def delayed_scope(factory):
        session = factory()
        try:
            yield session
            commit_time.append(time.monotonic())
            commit_started.set()
            time.sleep(1.0)
            session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    def analyze(*_args):
        monkeypatch.setattr("backend.persistence.analyses.session_scope", delayed_scope)
        return _valid_result()

    monkeypatch.setattr("backend.api.analyses.analyze_source", analyze)
    request_started = time.monotonic()

    response = _post(client)

    assert commit_started.is_set()
    assert commit_time[0] < request_started + 0.8
    assert time.monotonic() >= request_started + 0.8
    assert response.status_code == 201
    with app.state.auth_runtime.session_factory() as db:
        assert db.scalar(select(Analysis.status)) == "completed"


def test_claim_commit_crossing_deadline_is_awaited_then_attempt_failed(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, app, user_id = analysis_client
    commit_started = Event()
    commit_count = 0
    monkeypatch.setattr("backend.api.analyses.API_OPERATION_TIMEOUT_SECONDS", 0.8)

    @contextmanager
    def delayed_claim_scope(factory, *, before_commit=None, after_commit=None):
        nonlocal commit_count
        session = factory()
        try:
            yield session
            if before_commit is not None:
                before_commit()
            commit_count += 1
            if commit_count == 1:
                commit_started.set()
                time.sleep(1.0)
            session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            if after_commit is not None and before_commit is not None:
                after_commit()
            session.close()

    monkeypatch.setattr("backend.persistence.analyses.session_scope", delayed_claim_scope)

    response = _post(client)

    assert commit_started.is_set()
    _assert_error(response, 503, "analysis_unavailable")
    with app.state.auth_runtime.session_factory() as db:
        attempt = db.scalar(select(Analysis).where(Analysis.owner_user_id == user_id))
        assert attempt is not None
        assert attempt.status == "failed"


def test_claim_commit_error_attempts_cleanup_by_preallocated_claim_id(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, app, user_id = analysis_client
    commit_count = 0

    @contextmanager
    def ambiguous_claim_scope(factory, *, before_commit=None, after_commit=None):
        nonlocal commit_count
        session = factory()
        try:
            yield session
            if before_commit is not None:
                before_commit()
            commit_count += 1
            session.commit()
            if commit_count == 1:
                raise SQLAlchemyError("simulated lost commit acknowledgement")
        except BaseException:
            session.rollback()
            raise
        finally:
            if after_commit is not None and before_commit is not None:
                after_commit()
            session.close()

    monkeypatch.setattr("backend.persistence.analyses.session_scope", ambiguous_claim_scope)
    response = _post(client)

    _assert_error(response, 503, "analysis_unavailable")
    with app.state.auth_runtime.session_factory() as db:
        attempt = db.scalar(select(Analysis).where(Analysis.owner_user_id == user_id))
        assert attempt is not None
        assert attempt.status == "failed"


def test_confirmed_commit_failure_returns_safe_503_and_cleans_claim(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, app, user_id = analysis_client
    scope_count = 0

    @contextmanager
    def failing_completion_scope(factory):
        nonlocal scope_count
        scope_count += 1
        session = factory()
        try:
            yield session
            if scope_count == 1:
                raise SQLAlchemyError("sensitive commit failure")
            session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    def analyze(*_args):
        monkeypatch.setattr("backend.persistence.analyses.session_scope", failing_completion_scope)
        return _valid_result()

    monkeypatch.setattr("backend.api.analyses.analyze_source", analyze)
    response = _post(client)

    _assert_error(response, 503, "analysis_unavailable")
    assert "sensitive commit failure" not in response.text
    with app.state.auth_runtime.session_factory() as db:
        attempt = db.scalar(select(Analysis).where(Analysis.owner_user_id == user_id))
        assert attempt is not None
        assert attempt.status == "failed"
        assert db.scalar(select(FindingRecord.id)) is None


def test_async_timeout_during_analysis_cannot_reach_completion(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, app, user_id = analysis_client
    analyzer_started = Event()
    release_analyzer = Event()
    cleanup_finished = Event()
    completion_called = Event()
    original_finalize = AnalysisRepository.finalize_failed_attempt

    def blocked_analyzer(*_args):
        analyzer_started.set()
        assert release_analyzer.wait(timeout=3)
        return _valid_result()

    def observed_finalize(self, analysis_id, owner_id, error_code, **kwargs):
        try:
            return original_finalize(self, analysis_id, owner_id, error_code, **kwargs)
        finally:
            cleanup_finished.set()

    original_complete = AnalysisRepository.complete_claim

    def observed_complete(self, **kwargs):
        completion_called.set()
        return original_complete(self, **kwargs)

    monkeypatch.setattr("backend.api.analyses.API_OPERATION_TIMEOUT_SECONDS", 0.15)
    monkeypatch.setattr("backend.api.analyses.analyze_source", blocked_analyzer)
    monkeypatch.setattr(AnalysisRepository, "finalize_failed_attempt", observed_finalize)
    monkeypatch.setattr(AnalysisRepository, "complete_claim", observed_complete)

    response = _post(client)
    assert analyzer_started.is_set()
    _assert_error(response, 503, "analysis_unavailable")
    release_analyzer.set()
    assert cleanup_finished.wait(timeout=3)
    assert not completion_called.is_set()
    with app.state.auth_runtime.session_factory() as db:
        attempt = db.scalar(select(Analysis).where(Analysis.owner_user_id == user_id))
        assert attempt is not None
        assert attempt.status == "failed"


def test_overlapping_same_owner_requests_have_one_active_analysis(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, app, _user_id = analysis_client
    entered_analyzer = Event()
    release_analyzer = Event()

    def blocked_analysis(*_args):
        entered_analyzer.set()
        assert release_analyzer.wait(timeout=5)
        return _valid_result()

    monkeypatch.setattr("backend.api.analyses.analyze_source", blocked_analysis)
    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(_post, client)
        try:
            assert entered_analyzer.wait(timeout=5)
            competing = _post(client)
            _assert_error(competing, 409, "analysis_already_active")
        finally:
            release_analyzer.set()
        assert first.result(timeout=10).status_code == 201
    with app.state.auth_runtime.session_factory() as db:
        attempts = db.scalars(select(Analysis).where(Analysis.owner_user_id == _user_id)).all()
        assert sum(attempt.status == "completed" for attempt in attempts) == 1
        conflicts = [
            attempt for attempt in attempts if attempt.error_code == "analysis_already_active"
        ]
        assert len(conflicts) == 1
        assert conflicts[0].status == "failed"


def test_response_validation_failure_rolls_back_completion_and_removes_claim(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, app, user_id = analysis_client
    invalid_finding = Finding(
        "AST100",
        "x" * 121,
        "A message.",
        "info",
        1,
        1,
        "sample.py:1:1",
        "python_ast",
    )
    monkeypatch.setattr(
        "backend.api.analyses.analyze_source",
        lambda *_args: AnalysisResult("sample.py", (invalid_finding,), RuffStatus.COMPLETED),
    )

    response = _post(client)

    _assert_error(response, 503, "analysis_unavailable")
    with app.state.auth_runtime.session_factory() as db:
        attempt = db.scalar(select(Analysis).where(Analysis.owner_user_id == user_id))
        assert attempt is not None
        assert attempt.status == "failed"
        assert db.scalar(select(FindingRecord.id)) is None


def test_completion_database_failure_removes_transient_claim(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, app, user_id = analysis_client
    monkeypatch.setattr("backend.api.analyses.analyze_source", lambda *_args: _valid_result())

    def fail_completion(*_args, **_kwargs):
        raise SQLAlchemyError("sensitive commit detail")

    monkeypatch.setattr(AnalysisRepository, "complete_claim", fail_completion)
    response = _post(client)

    _assert_error(response, 503, "analysis_unavailable")
    assert "sensitive commit detail" not in response.text
    with app.state.auth_runtime.session_factory() as db:
        attempt = db.scalar(select(Analysis).where(Analysis.owner_user_id == user_id))
        assert attempt is not None
        assert attempt.status == "failed"


def test_history_cursor_pages_are_owner_scoped_and_metadata_only(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _app, _user_id = analysis_client
    monkeypatch.setattr("backend.api.analyses.analyze_source", lambda *_args: _valid_result())
    first = _post(client)
    second = _post(client)
    assert first.status_code == second.status_code == 201

    page_one = client.get("/api/v1/analyses?limit=1")
    assert page_one.status_code == 200
    page_one_body = page_one.json()
    assert len(page_one_body["items"]) == 1
    assert page_one_body["next_cursor"]
    assert "source_text" not in page_one.text
    assert "pass\\n" not in page_one.text

    page_two = client.get(
        "/api/v1/analyses", params={"limit": 1, "cursor": page_one_body["next_cursor"]}
    )
    assert page_two.status_code == 200
    assert len(page_two.json()["items"]) == 1
    assert page_two.json()["next_cursor"] is None
    assert page_one_body["items"][0]["analysis_id"] != page_two.json()["items"][0]["analysis_id"]


def test_history_rejects_invalid_cursor_with_safe_error(analysis_client) -> None:
    client, _app, _user_id = analysis_client
    response = client.get("/api/v1/analyses?cursor=not-a-valid-cursor!")
    _assert_error(response, 400, "invalid_cursor")
    assert "not-a-valid-cursor" not in response.text


def test_analysis_detail_returns_findings_without_source(analysis_client, monkeypatch) -> None:
    client, _app, _user_id = analysis_client
    monkeypatch.setattr("backend.api.analyses.analyze_source", lambda *_args: _valid_result())
    created = _post(client)
    analysis_id = created.json()["analysis_id"]

    response = client.get(f"/api/v1/analyses/{analysis_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["analysis_id"] == analysis_id
    assert body["filename"] == "sample.py"
    assert body["findings"][0]["rule_id"] == "AST100"
    assert body["findings"][0]["source_location"] == "sample.py:1:1"
    assert "source_text" not in response.text
    assert "pass\\n" not in response.text


def test_detail_and_delete_hide_foreign_owned_analysis(analysis_client, monkeypatch) -> None:
    client, app, _owner_id = analysis_client
    monkeypatch.setattr("backend.api.analyses.analyze_source", lambda *_args: _valid_result())
    created = _post(client)
    analysis_id = created.json()["analysis_id"]
    runtime = app.state.auth_runtime
    with runtime.session_factory.begin() as db:
        other = User(oidc_issuer="https://issuer.example", oidc_subject="other-history-user")
        db.add(other)
        db.flush()
        other_id = other.id
    other_session = runtime.sessions.create_session(other_id)
    client.cookies.set(
        SESSION_COOKIE_NAME,
        other_session.session_token,
        domain="app.example.test",
        path="/",
    )

    detail = client.get(f"/api/v1/analyses/{analysis_id}")
    deletion = _delete_analysis(client, f"/api/v1/analyses/{analysis_id}")
    history = client.get("/api/v1/analyses")
    missing_detail = client.get("/api/v1/analyses/an_00000000-0000-0000-0000-000000000000")
    missing_delete = _delete_analysis(
        client, "/api/v1/analyses/an_00000000-0000-0000-0000-000000000000"
    )

    _assert_error(detail, 404, "analysis_not_found")
    _assert_error(deletion, 404, "analysis_not_found")
    _assert_error(missing_detail, 404, "analysis_not_found")
    _assert_error(missing_delete, 404, "analysis_not_found")
    assert history.status_code == 200
    assert history.json()["items"] == []
    for inaccessible in (detail, deletion, missing_detail, missing_delete):
        assert inaccessible.json()["error"]["message"] == "The analysis was not found."
    with runtime.session_factory() as db:
        assert db.scalar(select(Analysis.id)) is not None


def test_delete_completed_analysis_cascades_and_detaches_usage_ledger(
    analysis_client, monkeypatch
) -> None:
    client, app, _user_id = analysis_client
    monkeypatch.setattr("backend.api.analyses.analyze_source", lambda *_args: _valid_result())
    created = _post(client)
    analysis_id = UUID(created.json()["analysis_id"].removeprefix("an_"))
    with app.state.auth_runtime.session_factory.begin() as db:
        db.add(
            Suggestion(
                analysis_id=analysis_id,
                ordinal=0,
                text="Consider a clearer name.",
                advisory=True,
                model_identifier="test-model",
            )
        )
        db.add(
            AIUsageCall(
                analysis_id=analysis_id,
                day_utc=date.today(),
                state="reserved",
                reserved_cost_usd=Decimal("0"),
                model_identifier="test-model",
                retention_expires_at=datetime.now(UTC) + timedelta(days=62),
            )
        )

    response = _delete_analysis(client, f"/api/v1/analyses/an_{analysis_id}")

    assert response.status_code == 204
    assert response.content == b""
    with app.state.auth_runtime.session_factory() as db:
        assert db.get(Analysis, analysis_id) is None
        assert (
            db.scalar(select(FindingRecord.id).where(FindingRecord.analysis_id == analysis_id))
            is None
        )
        assert db.scalar(select(Suggestion.id).where(Suggestion.analysis_id == analysis_id)) is None
        usage = db.scalar(select(AIUsageCall).where(AIUsageCall.analysis_id.is_(None)))
        assert usage is not None


def test_delete_expired_completed_is_allowed_but_processing_claim_is_not(
    analysis_client, monkeypatch
) -> None:
    client, app, user_id = analysis_client
    monkeypatch.setattr("backend.api.analyses.analyze_source", lambda *_args: _valid_result())
    completed = _post(client)
    expired_id = UUID(completed.json()["analysis_id"].removeprefix("an_"))
    with app.state.auth_runtime.session_factory.begin() as db:
        analysis = db.get(Analysis, expired_id)
        analysis.retention_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    claim = AnalysisRepository(app.state.auth_runtime.session_factory).create_claim(
        user_id, False, time.monotonic() + 20
    )

    expired_detail = client.get(f"/api/v1/analyses/an_{expired_id}")
    expired_delete = _delete_analysis(client, f"/api/v1/analyses/an_{expired_id}")
    processing_delete = _delete_analysis(client, f"/api/v1/analyses/an_{claim.id}")

    _assert_error(expired_detail, 404, "analysis_not_found")
    assert expired_delete.status_code == 204
    _assert_error(processing_delete, 404, "analysis_not_found")
    with app.state.auth_runtime.session_factory() as db:
        assert db.get(Analysis, claim.id).status == "processing"


def test_renewal_storage_error_preserves_completed_write(analysis_client, monkeypatch, caplog):
    client, app, _ = analysis_client
    sessions = app.state.auth_runtime.sessions
    validate = sessions.validate_session

    def fail_renewal(token, *, touch=True):
        if touch:
            raise SQLAlchemyError("sensitive database details")
        return validate(token, touch=False)

    monkeypatch.setattr(sessions, "validate_session", fail_renewal)
    monkeypatch.setattr("backend.api.analyses.analyze_source", lambda *_args: _valid_result())
    assert _post(client).status_code == 201
    assert "Session idle renewal failed" in caplog.text
    assert "sensitive database details" not in caplog.text


def test_analysis_timestamps_use_database_time_across_clock_skew(analysis_client, monkeypatch):
    client, app, _ = analysis_client
    clock = datetime.now(UTC) + timedelta(seconds=10)
    start = clock
    monkeypatch.setattr(
        "backend.persistence.analyses._database_now",
        lambda _db: literal(clock, type_=DateTime(timezone=True)),
    )

    def analyze(*args):
        nonlocal clock
        clock += timedelta(milliseconds=250)
        return _valid_result()

    monkeypatch.setattr("backend.api.analyses.analyze_source", analyze)
    created = _post(client)
    assert created.status_code == 201
    result = created.json()
    assert datetime.fromisoformat(result["created_at"]) == start
    assert datetime.fromisoformat(result["completed_at"]) == clock
    with app.state.auth_runtime.session_factory() as db:
        row = db.scalar(select(Analysis))
        assert row.finished_at.replace(tzinfo=UTC) == clock
        assert row.retention_expires_at - row.finished_at == timedelta(days=30)
    clock += timedelta(seconds=1)
    path = "/api/v1/analyses/" + result["analysis_id"]
    report = client.get(path + "/reports/json").json()
    assert datetime.fromisoformat(report["generated_at"]) == clock
    assert datetime.fromisoformat(report["completed_at"]) == start + timedelta(milliseconds=250)


def test_idle_renewal_only_after_successful_activity(analysis_client, monkeypatch) -> None:
    client, app, _ = analysis_client
    runtime = app.state.auth_runtime
    monkeypatch.setattr("backend.api.analyses.analyze_source", lambda *_args: _valid_result())
    now = datetime.now(UTC) + timedelta(minutes=20)
    monkeypatch.setattr(runtime.sessions, "_clock", lambda: now)

    def expiry():
        with runtime.session_factory() as db:
            return db.scalar(select(SessionRecord.expires_at)).replace(tzinfo=UTC)

    original = expiry()
    headers = _analysis_security_headers(client)
    assert expiry() == original
    base = "/api/v1/analyses"
    assert _post(client, include_security=False, headers={"Origin": ORIGIN}).status_code == 403
    assert _post(client, {}).status_code == 422
    assert expiry() == original
    created = _post(client)
    assert created.status_code == 201
    assert expiry() == now + timedelta(minutes=30)
    detail = f"{base}/{created.json()['analysis_id']}"
    for path in (base, detail, f"{detail}/reports/json"):
        now += timedelta(minutes=12)
        assert client.get(path).status_code == 200
        assert expiry() == now + timedelta(minutes=30)
    now += timedelta(minutes=1)
    assert client.delete(detail, headers=headers).status_code == 204
    last = expiry()
    assert last == now + timedelta(minutes=30)
    now += timedelta(minutes=1)
    assert client.get(detail).status_code == 404
    assert client.get(f"{detail}/reports/json").status_code == 404
    assert expiry() == last
    now = last
    assert client.get(base).status_code == 401
    assert expiry() == last


def test_delete_requires_exact_origin_and_valid_csrf(analysis_client, monkeypatch) -> None:
    client, app, _user_id = analysis_client
    monkeypatch.setattr("backend.api.analyses.analyze_source", lambda *_args: _valid_result())
    created = _post(client)
    analysis_id = created.json()["analysis_id"]
    csrf = client.get("/auth/csrf", headers={"Origin": ORIGIN}).json()["csrf_token"]

    rejected_origin = client.delete(
        f"/api/v1/analyses/{analysis_id}",
        headers={"Origin": "https://untrusted.example", "X-CSRF-Token": csrf},
    )
    invalid_csrf = client.delete(
        f"/api/v1/analyses/{analysis_id}",
        headers={"Origin": ORIGIN, "X-CSRF-Token": "invalid-proof"},
    )

    _assert_error(rejected_origin, 403, "origin_not_allowed")
    _assert_error(invalid_csrf, 403, "csrf_invalid")
    with app.state.auth_runtime.session_factory() as db:
        assert db.scalar(select(Analysis.id)) is not None


def test_cors_preflight_allows_delete_only_for_configured_origin(analysis_client) -> None:
    client, _app, _user_id = analysis_client
    preflight = client.options(
        "/api/v1/analyses/an_example",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "DELETE",
            "Access-Control-Request-Headers": "x-csrf-token",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == ORIGIN
    assert preflight.headers["access-control-allow-credentials"] == "true"
    assert "DELETE" in preflight.headers["access-control-allow-methods"]
    assert "*" not in preflight.headers["access-control-allow-origin"]

    rejected = client.options(
        "/api/v1/analyses/an_example",
        headers={
            "Origin": "https://untrusted.example",
            "Access-Control-Request-Method": "DELETE",
        },
    )
    assert rejected.status_code == 400
    assert "access-control-allow-origin" not in rejected.headers


def test_rolling_minute_quota_denies_without_inserting_an_attempt(analysis_client) -> None:
    _client, app, user_id = analysis_client
    repository = AnalysisRepository(app.state.auth_runtime.session_factory)
    now = datetime.now(UTC)
    with app.state.auth_runtime.session_factory.begin() as db:
        db.add_all(
            _completed_attempt(user_id, now - timedelta(seconds=30, microseconds=index))
            for index in range(5)
        )

    with pytest.raises(AnalysisQuotaExceeded):
        repository.admit_attempt(user_id, time.monotonic() + 20)

    with app.state.auth_runtime.session_factory() as db:
        assert db.scalar(select(func.count(Analysis.id))) == 5


def test_daily_quota_uses_utc_calendar_day_and_records_the_sixtieth_attempt(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    _client, app, user_id = analysis_client
    fixed_now = datetime(2026, 6, 7, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(
        "backend.persistence.analyses._database_now",
        lambda _db: literal(fixed_now, type_=DateTime(timezone=True)),
    )
    with app.state.auth_runtime.session_factory.begin() as db:
        db.add_all(
            _completed_attempt(user_id, fixed_now - timedelta(seconds=90, microseconds=index))
            for index in range(59)
        )
    repository = AnalysisRepository(app.state.auth_runtime.session_factory)

    admission = repository.admit_attempt(user_id, time.monotonic() + 20)
    assert not admission.active_conflict
    assert repository.finalize_failed_attempt(admission.analysis_id, user_id, "invalid_input")
    with pytest.raises(AnalysisQuotaExceeded):
        repository.admit_attempt(user_id, time.monotonic() + 20)

    with app.state.auth_runtime.session_factory() as db:
        assert db.scalar(select(func.count(Analysis.id))) == 60


def test_quota_is_checked_before_body_parsing_and_rejection_adds_no_attempt(
    analysis_client,
) -> None:
    client, app, user_id = analysis_client
    repository = AnalysisRepository(app.state.auth_runtime.session_factory)
    for _ in range(5):
        admission = repository.admit_attempt(user_id, time.monotonic() + 20)
        assert repository.finalize_failed_attempt(admission.analysis_id, user_id, "invalid_request")

    response = client.post(
        "/api/v1/analyses",
        content=b"not-json",
        headers={"Content-Type": "application/json", **_analysis_security_headers(client)},
    )

    _assert_error(response, 429, "rate_limit_exceeded")
    with app.state.auth_runtime.session_factory() as db:
        assert db.scalar(select(func.count(Analysis.id))) == 5


def test_rejected_csrf_does_not_consume_analysis_quota(analysis_client) -> None:
    client, app, user_id = analysis_client
    now = datetime.now(UTC)
    with app.state.auth_runtime.session_factory.begin() as db:
        db.add_all(
            _completed_attempt(user_id, now - timedelta(seconds=30, microseconds=index))
            for index in range(5)
        )

    rejected = _post(
        client,
        include_security=False,
        headers={"Origin": ORIGIN, "X-CSRF-Token": "invalid-proof"},
    )
    _assert_error(rejected, 403, "csrf_invalid")
    assert _analysis_attempt_count(app, user_id) == 5

    quota_rejected = _post(client)

    _assert_error(quota_rejected, 429, "rate_limit_exceeded")
    assert _analysis_attempt_count(app, user_id) == 5


def test_active_conflict_is_a_failed_attempt_not_a_second_processing_claim(
    analysis_client,
) -> None:
    _client, app, user_id = analysis_client
    repository = AnalysisRepository(app.state.auth_runtime.session_factory)
    active = repository.create_claim(user_id, False, time.monotonic() + 20)

    conflict = repository.admit_attempt(user_id, time.monotonic() + 20)

    assert conflict.active_conflict
    with app.state.auth_runtime.session_factory() as db:
        records = db.scalars(select(Analysis).where(Analysis.owner_user_id == user_id)).all()
        assert sum(record.status == "processing" for record in records) == 1
        failed = next(record for record in records if record.id == conflict.analysis_id)
        assert failed.status == "failed"
        assert failed.error_code == "analysis_already_active"
        assert failed.retention_expires_at - failed.finished_at == timedelta(hours=24)
        assert db.get(Analysis, active.id).status == "processing"


def test_stale_processing_attempt_is_retained_as_failed_and_counted(analysis_client) -> None:
    _client, app, user_id = analysis_client
    repository = AnalysisRepository(app.state.auth_runtime.session_factory)
    stale = repository.create_claim(user_id, False, time.monotonic() + 20)
    with app.state.auth_runtime.session_factory.begin() as db:
        db.get(Analysis, stale.id).lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)

    admission = repository.admit_attempt(user_id, time.monotonic() + 20)

    assert not admission.active_conflict
    with app.state.auth_runtime.session_factory() as db:
        failed = db.get(Analysis, stale.id)
        assert failed is not None
        assert failed.status == "failed"
        assert failed.error_code == "analysis_abandoned"
        assert failed.retention_expires_at - failed.finished_at == timedelta(hours=24)
        assert db.get(Analysis, admission.analysis_id).status == "processing"


@pytest.mark.parametrize(
    "ext,bad,good",
    [
        ("py", "if True", "if True: pass"),
        ("java", "class A {", "class A {}"),
        ("c", "int a = ;", "int a = 1;"),
        ("cpp", "int a = ;", "int a = 1;"),
        ("js", "const x = ;", "const x = 1;"),
        ("ts", "let x: number = ;", "let x: number = 1;"),
        ("go", "package main\nfunc main(){", "package main\nfunc main(){}\n"),
    ],
)
def test_cloud_review(analysis_client, monkeypatch, ext, bad, good):
    from backend import gemini

    client, _, _ = analysis_client
    result = _post(
        client, {"source": {"kind": "text", "filename": "sample." + ext, "source_text": bad}}
    )
    payload = {"analysis_id": result.json()["analysis_id"], "source": bad, "consent": True}

    def send(**changes):
        return client.post(
            "/api/v1/analyses/gemini",
            json={**payload, **changes},
            headers=_analysis_security_headers(client),
        )

    monkeypatch.setenv("PROOFTEST_GEMINI_ENABLED", "false")
    assert send().status_code == 503
    monkeypatch.setenv("PROOFTEST_GEMINI_ENABLED", "true")
    monkeypatch.setenv("GEMINI_API_KEY", "fake-test-provider-key")

    async def generate(key, message):
        assert "issues" in message and "sample." not in message
        return gemini.Review(explanation="Fix syntax", example=good, corrected_code=good), {}

    monkeypatch.setattr(gemini, "generate", generate)
    assert send(consent=False).status_code == 422
    assert send(source="password = 'private'").status_code == 422
    assert send(source="a" * 6145).status_code == 422
    response = send()
    assert response.status_code == 200, response.text
    assert response.json()["check"]["remaining"] == 0
    assert response.json()["corrected_code"] == good
    assert send().status_code == 429


@pytest.mark.parametrize(
    "mode", ["success", "timeout", "blocked", "truncated", "malformed", "secret"]
)
def test_gemini_wire(monkeypatch, mode):
    import json

    from backend import gemini

    original = httpx.AsyncClient

    def fake(request):
        assert request.headers["x-goog-api-key"] == "test-only-key"
        assert request.url.query == b""
        assert json.loads(request.content)["generationConfig"]["maxOutputTokens"] == 800
        if mode == "timeout":
            raise httpx.ReadTimeout("timeout")
        if mode == "blocked":
            return httpx.Response(200, json={"candidates": []})
        reply = {
            "explanation": "Missing colon",
            "example": "if ok: pass",
            "corrected_code": "if ok: pass",
        }
        if mode == "secret":
            reply["corrected_code"] = "password='abc'"
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "finishReason": "MAX_TOKENS" if mode == "truncated" else "STOP",
                        "content": {
                            "parts": [{"text": "{}" if mode == "malformed" else json.dumps(reply)}]
                        },
                    }
                ]
            },
        )

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(fake), **kw)
    )
    task = gemini.generate("test-only-key", "review")
    if mode == "success":
        assert asyncio.run(task)[0].corrected_code == "if ok: pass"
    else:
        with pytest.raises((httpx.ReadTimeout, ValueError, IndexError)):
            asyncio.run(task)


def test_gemini_failure_is_private(analysis_client, monkeypatch):
    from backend import gemini

    client, _, _ = analysis_client
    aid = _post(client).json()["analysis_id"]
    monkeypatch.setenv("PROOFTEST_GEMINI_ENABLED", "true")
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")

    async def fail(*args):
        raise TimeoutError("private-provider-data")

    monkeypatch.setattr(gemini, "generate", fail)
    payload = {"analysis_id": aid, "source": "pass", "consent": True}
    url = "/api/v1/analyses/gemini"
    assert client.post(url, json=payload, headers={"Origin": ORIGIN}).status_code == 403
    response = client.post(url, json=payload, headers=_analysis_security_headers(client))
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "ai_timeout"
    retry = client.post(url, json=payload, headers=_analysis_security_headers(client))
    assert retry.status_code == 429
    assert "Failed attempts count" in retry.text
    assert "private-provider-data" not in response.text
    assert client.get("/api/v1/analyses/" + aid).status_code == 200


@pytest.mark.parametrize("separator", [r"\n", ""])
def test_cloud_escaped_lines(analysis_client, monkeypatch, separator):
    from backend import gemini

    client, _, _ = analysis_client
    bad = 'const s = "\\n";\nif (s == "x") {}\n'
    good = bad.replace(" == ", " === ")
    result = _post(client, {"source": {"kind": "text", "filename": "s.js", "source_text": bad}})
    monkeypatch.setenv("PROOFTEST_GEMINI_ENABLED", "true")
    monkeypatch.setenv("GEMINI_API_KEY", "fake-test-provider-key")

    async def generate(*args):
        return gemini.Review(
            explanation="Strict equality",
            example=good,
            corrected_code=good.replace("\n", separator),
        ), {}

    monkeypatch.setattr(gemini, "generate", generate)
    response = client.post(
        "/api/v1/analyses/gemini",
        json={"analysis_id": result.json()["analysis_id"], "source": bad, "consent": True},
        headers=_analysis_security_headers(client),
    )
    assert response.json()["corrected_code"] == good
    assert response.json()["check"]["remaining"] == 0
    assert response.json()["example"] == 'Before: if (s == "x") {}\nAfter: if (s === "x") {}'


def test_requirements_need_separate_permission(analysis_client, monkeypatch):
    from backend import gemini

    client, _, _ = analysis_client
    aid = _post(client).json()["analysis_id"]
    monkeypatch.setenv("PROOFTEST_GEMINI_ENABLED", "true")
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")

    async def generate(key, message):
        assert "Return zero" in message and "uncertain" in message
        return gemini.Review(explanation="Uncertain", example="0", corrected_code=""), {}

    monkeypatch.setattr(gemini, "generate", generate)
    body = {"analysis_id": aid, "source": "pass", "consent": True, "requirements": "Return zero"}

    def send(**options):
        return client.post(
            "/api/v1/analyses/gemini",
            json={**body, **options},
            headers=_analysis_security_headers(client),
        )

    assert send().status_code == 422
    for invalid in ([], "x" * 2001, "x\n" * 21, "password=sample"):
        assert send(share_requirements=True, requirements=invalid).status_code == 422
    assert send(share_requirements=True).status_code == 200


def test_local_python_contract(analysis_client, monkeypatch):
    from backend.api import python_tests as sandbox

    client, app, _ = analysis_client
    aid = _post(client).json()["analysis_id"]
    calls = []
    monkeypatch.setattr(sandbox, "_recent", sandbox.deque())

    def check(source, stdin, expected):
        calls.append((source, stdin, expected))
        return {"status": "passed", "stdout": "ok"}

    monkeypatch.setattr(sandbox, "run_case", check)
    endpoint = "/api/v1/analyses/python-tests"
    payload = {
        "analysis_id": aid,
        "consent": True,
        "draft": "print('ok')",
        "cases": [{"stdin": "", "expected": "ok"}],
    }

    def send(**changes):
        return client.post(
            endpoint, json={**payload, **changes}, headers=_analysis_security_headers(client)
        )

    monkeypatch.delenv("PROOFTEST_LOCAL_PYTHON", raising=False)
    assert send().status_code == 403
    monkeypatch.setenv("PROOFTEST_LOCAL_PYTHON", "1")
    assert send().status_code == 403
    monkeypatch.setattr(sandbox, "is_local", lambda _: True)
    app.state.local_python = False
    assert send().status_code == 403
    app.state.local_python = True
    assert client.post(endpoint, json=payload, headers={"Origin": ORIGIN}).status_code == 403
    assert send(consent=False).status_code == 422
    assert send(consent=1).status_code == 422
    assert send(cases=[]).status_code == 422
    assert send(cases=payload["cases"] * 6).status_code == 422
    assert send(draft="x" * 32769).status_code == 422
    assert send(analysis_id="an_00000000-0000-0000-0000-000000000000").status_code == 404
    assert not calls
    result = send()
    assert result.status_code == 200
    assert result.json()["results"][0]["status"] == "passed"
    assert len(result.json()["draft_sha256"]) == 64
    assert calls == [("print('ok')", "", "ok")]


def test_python_verification_rate_and_concurrency(monkeypatch):
    from backend.api import python_tests as sandbox

    job = sandbox.Verification(
        analysis_id="example",
        consent=True,
        draft="pass",
        cases=[{"stdin": "", "expected": ""}],
    )
    monkeypatch.setattr(sandbox, "_recent", sandbox.deque([sandbox.time.monotonic()] * 15))
    monkeypatch.setattr(sandbox, "run_case", lambda *_: pytest.fail("unexpected execution"))
    assert sandbox.verify(job) is None
    sandbox._recent.clear()
    with sandbox._gate:
        assert sandbox.verify(job) is None


def test_python_local_boundary():
    from starlette.requests import Request

    from backend.api.python_tests import is_local

    local = {
        "type": "http",
        "client": ("127.0.0.1", 50000),
        "headers": [(b"origin", b"http://localhost:5173")],
    }
    assert is_local(Request(local))
    assert not is_local(Request({**local, "client": ("192.0.2.1", 50000)}))
    assert not is_local(Request({**local, "headers": [(b"origin", b"https://example.org")]}))
    assert not is_local(
        Request({**local, "headers": [*local["headers"], (b"forwarded", b"for=x")]})
    )


def test_remote_worker_contract(analysis_client, monkeypatch):
    from backend.api import python_tests as sandbox

    client, app, _ = analysis_client
    aid = _post(client).json()["analysis_id"]
    monkeypatch.setenv("PROOFTEST_ISOLATED_WORKER", "1")
    monkeypatch.delenv("PROOFTEST_LOCAL_PYTHON", raising=False)
    monkeypatch.setattr(sandbox, "verify", lambda *_: pytest.fail("local fallback"))
    endpoint = "/api/v1/analyses/code-tests"
    payload = {
        "analysis_id": aid,
        "consent": True,
        "draft": "print('ok')",
        "cases": [{"stdin": "", "expected": "ok"}],
    }
    calls = []

    async def unavailable(job, language, user, request):
        calls.append(language)
        raise RuntimeError

    monkeypatch.setattr(sandbox, "verify_remote", unavailable)
    assert client.post(endpoint, json=payload, headers={"Origin": ORIGIN}).status_code == 403
    headers = _analysis_security_headers(client)
    assert client.post(endpoint, json=payload, headers=headers).status_code == 503
    credential = "GOCSPX-" + "x" * 32
    for field in ({"draft": credential}, {"cases": [{"stdin": credential, "expected": ""}]}):
        response = client.post(endpoint, json={**payload, **field}, headers=headers)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "sensitive_input"
        assert credential not in response.text
    for failure, code, retry in (
        (sandbox.WorkerQuota, "sandbox_quota", "60"),
        (sandbox.WorkerBusy, "busy", "5"),
    ):

        async def refused(*args, reason=failure):
            raise reason

        monkeypatch.setattr(sandbox, "verify_remote", refused)
        response = client.post(endpoint, json=payload, headers=headers)
        assert response.status_code == 429
        assert response.json()["error"]["code"] == code
        assert response.headers["retry-after"] == retry
    monkeypatch.setattr(sandbox, "verify_remote", unavailable)
    runtime = app.state.auth_runtime
    with runtime.session_factory.begin() as db:
        other = User(oidc_issuer="https://issuer.example", oidc_subject="other-worker-user")
        db.add(other)
        db.flush()
        other_id = other.id
    session = runtime.sessions.create_session(other_id)
    client.cookies.set(
        SESSION_COOKIE_NAME, session.session_token, domain="app.example.test", path="/"
    )
    headers = {"Origin": ORIGIN, "X-CSRF-Token": session.csrf_token}
    assert client.post(endpoint, json=payload, headers=headers).status_code == 404
    assert calls == ["py"]
