"""API and persistence tests for authenticated synchronous analysis."""

from __future__ import annotations

import asyncio
import base64
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import StaticPool

from backend.analysis_engine import AnalysisResult, AnalysisWorkerError, Finding, RuffStatus
from backend.api.analyses import MAX_REQUEST_BODY_BYTES, AnalysisBodyLimitMiddleware
from backend.api.app import create_app
from backend.api.dependencies import SESSION_COOKIE_NAME
from backend.core.config import Settings
from backend.persistence.analyses import (
    PROCESSING_LEASE_SECONDS,
    ActiveAnalysisExists,
    AnalysisClaimUnavailable,
    AnalysisRepository,
)
from backend.persistence.models import Analysis, Base, User
from backend.persistence.models import Finding as FindingRecord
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


def _post(client: TestClient, payload: object | None = None, **kwargs):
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
    client, _app, _user_id = analysis_client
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
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == ORIGIN
    assert allowed.headers["access-control-allow-credentials"] == "true"
    assert "content-type" in allowed.headers["access-control-allow-headers"].casefold()


def test_authentication_is_required_before_json_validation(analysis_client) -> None:
    client, _app, _user_id = analysis_client
    client.cookies.clear()

    response = client.post(
        "/api/v1/analyses", content=b"not-json", headers={"Content-Type": "application/json"}
    )

    _assert_error(response, 401, "unauthenticated")


def test_malformed_json_returns_safe_400(analysis_client) -> None:
    client, _app, _user_id = analysis_client

    response = client.post(
        "/api/v1/analyses", content=b"{", headers={"Content-Type": "application/json"}
    )

    _assert_error(response, 400, "invalid_request")


def test_expired_api_operation_budget_returns_safe_503(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, app, user_id = analysis_client
    monkeypatch.setattr("backend.api.analyses.API_OPERATION_TIMEOUT_SECONDS", 0.0)

    response = _post(client)

    _assert_error(response, 503, "analysis_unavailable")
    with app.state.auth_runtime.session_factory() as db:
        assert db.scalar(select(Analysis.id).where(Analysis.owner_user_id == user_id)) is None


def test_asgi_operation_deadline_returns_safe_503(
    monkeypatch: pytest.MonkeyPatch,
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
        headers={"Content-Type": "application/json"},
    )

    _assert_error(response, 422, "invalid_input")


def test_body_limit_rejects_before_authentication_or_json_parsing(analysis_client) -> None:
    client, _app, _user_id = analysis_client
    client.cookies.clear()

    response = client.post(
        "/api/v1/analyses",
        content=b" " * (MAX_REQUEST_BODY_BYTES + 1),
        headers={"Content-Type": "application/json"},
    )

    _assert_error(response, 413, "request_too_large")


def test_source_limit_returns_413(analysis_client) -> None:
    client, _app, _user_id = analysis_client
    response = _post(
        client,
        {
            "source": {
                "kind": "text",
                "filename": "sample.py",
                "source_text": "x" * (256 * 1024 + 1),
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


def test_analysis_failure_removes_transient_claim(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, app, user_id = analysis_client

    def fail_analysis(*_args):
        raise AnalysisWorkerError("ast_timeout", "Analysis worker timed out.")

    monkeypatch.setattr("backend.api.analyses.analyze_source", fail_analysis)
    response = _post(client)

    _assert_error(response, 503, "analysis_unavailable")
    with app.state.auth_runtime.session_factory() as db:
        assert db.scalar(select(Analysis.id).where(Analysis.owner_user_id == user_id)) is None


def test_database_failure_returns_safe_503(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _app, _user_id = analysis_client

    def fail_claim(*_args, **_kwargs):
        raise SQLAlchemyError("sensitive database detail")

    monkeypatch.setattr(AnalysisRepository, "create_claim", fail_claim)
    response = _post(client)

    _assert_error(response, 503, "analysis_unavailable")
    assert "sensitive database detail" not in response.text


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


def test_claim_commit_crossing_deadline_is_awaited_then_claim_removed(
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
        assert db.scalar(select(Analysis.id).where(Analysis.owner_user_id == user_id)) is None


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
        assert db.scalar(select(Analysis.id).where(Analysis.owner_user_id == user_id)) is None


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
        assert db.scalar(select(Analysis.id).where(Analysis.owner_user_id == user_id)) is None
        assert db.scalar(select(FindingRecord.id)) is None


def test_async_timeout_during_analysis_cannot_reach_completion(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, app, user_id = analysis_client
    analyzer_started = Event()
    release_analyzer = Event()
    cleanup_finished = Event()
    completion_called = Event()
    original_remove = AnalysisRepository.remove_claim

    def blocked_analyzer(*_args):
        analyzer_started.set()
        assert release_analyzer.wait(timeout=3)
        return _valid_result()

    def observed_remove(self, analysis_id, owner_id):
        try:
            return original_remove(self, analysis_id, owner_id)
        finally:
            cleanup_finished.set()

    original_complete = AnalysisRepository.complete_claim

    def observed_complete(self, **kwargs):
        completion_called.set()
        return original_complete(self, **kwargs)

    monkeypatch.setattr("backend.api.analyses.API_OPERATION_TIMEOUT_SECONDS", 0.15)
    monkeypatch.setattr("backend.api.analyses.analyze_source", blocked_analyzer)
    monkeypatch.setattr(AnalysisRepository, "remove_claim", observed_remove)
    monkeypatch.setattr(AnalysisRepository, "complete_claim", observed_complete)

    response = _post(client)
    assert analyzer_started.is_set()
    _assert_error(response, 503, "analysis_unavailable")
    release_analyzer.set()
    assert cleanup_finished.wait(timeout=3)
    assert not completion_called.is_set()
    with app.state.auth_runtime.session_factory() as db:
        assert db.scalar(select(Analysis.id).where(Analysis.owner_user_id == user_id)) is None


def test_overlapping_same_owner_requests_have_one_active_analysis(
    analysis_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _app, _user_id = analysis_client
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
        assert db.scalar(select(Analysis.id).where(Analysis.owner_user_id == user_id)) is None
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
        assert db.scalar(select(Analysis.id).where(Analysis.owner_user_id == user_id)) is None
