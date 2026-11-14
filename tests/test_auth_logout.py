"""API tests for secure session logout and revocation."""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import StaticPool

from backend.api.app import create_app
from backend.api.dependencies import SESSION_COOKIE_NAME
from backend.core.config import Settings
from backend.persistence.models import Session as SessionRecord
from backend.persistence.models import User
from backend.security.tokens import CSRFKeyRing, CSRFTokenManager, sha256_digest

TEST_ORIGINS = ("https://app.example.test", "https://alternate.example.test")
TEST_FERNET_KEY = base64.urlsafe_b64encode(b"l" * 32)


@pytest.fixture
def logout_context():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    User.__table__.create(engine)
    SessionRecord.__table__.create(engine)
    settings = Settings(
        database_url="sqlite+pysqlite:///:memory:",
        google_oidc_client_id="logout-test-client.apps.googleusercontent.com",
        google_oidc_client_secret="logout-test-secret",
        google_oidc_redirect_uri=f"{TEST_ORIGINS[0]}/auth/callback",
        frontend_origins=TEST_ORIGINS,
        pkce_encryption_keys=(TEST_FERNET_KEY,),
        csrf_key_ring=CSRFKeyRing(
            "active",
            {"active": b"a" * 32, "previous": b"p" * 32},
            {"previous": datetime.now(UTC) + timedelta(hours=6)},
        ),
    )
    app = create_app(
        settings=settings,
        database_engine_factory=lambda _settings: engine,
        provider_transport=httpx.MockTransport(lambda _request: httpx.Response(404)),
    )
    with TestClient(app, base_url=f"{TEST_ORIGINS[0]}/") as client:
        runtime = app.state.auth_runtime
        with runtime.session_factory.begin() as db:
            user = User(oidc_issuer="https://issuer.example", oidc_subject="logout-subject")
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
        yield client, app, credentials, user_id
    engine.dispose()


def _logout(client: TestClient, *, origin: str | None = TEST_ORIGINS[0], csrf: str | None = None):
    headers = {}
    if origin is not None:
        headers["Origin"] = origin
    if csrf is not None:
        headers["X-CSRF-Token"] = csrf
    return client.post("/auth/logout", headers=headers)


def _assert_error(response: httpx.Response, status_code: int, code: str) -> None:
    assert response.status_code == status_code
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "request_id"}
    assert body["error"]["code"] == code
    UUID(body["error"]["request_id"])


def _session_record(app, session_id):
    with app.state.auth_runtime.session_factory() as db:
        return db.scalar(select(SessionRecord).where(SessionRecord.id == session_id))


def test_logout_revokes_session_and_clears_cookie_with_host_attributes(logout_context):
    client, app, credentials, _user_id = logout_context
    before = _session_record(app, credentials.session_id)
    assert before is not None
    original_expiry = before.expires_at

    response = _logout(client, csrf=credentials.csrf_token)

    assert response.status_code == 204
    assert response.content == b""
    record = _session_record(app, credentials.session_id)
    assert record is not None and record.revoked_at is not None
    assert record.expires_at == original_expiry
    assert credentials.session_token not in response.text
    cookie = response.headers["set-cookie"].lower()
    assert f'{SESSION_COOKIE_NAME.lower()}=""' in cookie
    assert "secure" in cookie
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "path=/" in cookie
    assert "domain=" not in cookie
    assert "max-age=0" in cookie


@pytest.mark.parametrize("cookie_value", [None, "", "malformed-session"])
def test_logout_missing_or_malformed_session_returns_401_and_clears_cookie(
    logout_context, cookie_value
):
    client, _app, _credentials, _user_id = logout_context
    client.cookies.clear()
    if cookie_value is not None:
        client.cookies.set(SESSION_COOKIE_NAME, cookie_value, domain="app.example.test", path="/")

    response = _logout(client, csrf="invalid")

    _assert_error(response, 401, "unauthenticated")
    assert SESSION_COOKIE_NAME.lower() in response.headers.get("set-cookie", "").lower()


@pytest.mark.parametrize("state", ["expired", "revoked"])
def test_logout_expired_or_revoked_session_returns_401_and_clears_cookie(logout_context, state):
    client, app, credentials, _user_id = logout_context
    values = (
        {"created_at": datetime.now(UTC) - timedelta(hours=1), "expires_at": datetime.now(UTC)}
        if state == "expired"
        else {"revoked_at": datetime.now(UTC)}
    )
    with app.state.auth_runtime.session_factory.begin() as db:
        db.execute(
            update(SessionRecord).where(SessionRecord.id == credentials.session_id).values(**values)
        )

    response = _logout(client, csrf=credentials.csrf_token)

    _assert_error(response, 401, "unauthenticated")
    assert "max-age=0" in response.headers["set-cookie"].lower()


@pytest.mark.parametrize("csrf", [None, "invalid-csrf-proof"])
def test_logout_rejects_missing_or_invalid_csrf_without_revoking_or_clearing_cookie(
    logout_context, csrf
):
    client, app, credentials, _user_id = logout_context

    response = _logout(client, csrf=csrf)

    _assert_error(response, 403, "csrf_invalid")
    assert response.headers.get("set-cookie") is None
    record = _session_record(app, credentials.session_id)
    assert record is not None and record.revoked_at is None
    assert credentials.session_token not in response.text
    assert credentials.csrf_token not in response.text


def test_logout_rejects_stale_csrf_after_bootstrap_rotation(logout_context):
    client, app, credentials, _user_id = logout_context
    old_manager = CSRFTokenManager(CSRFKeyRing("previous", {"previous": b"p" * 32}, {}))
    stale_token = old_manager.issue(credentials.session_token)
    with app.state.auth_runtime.session_factory.begin() as db:
        db.execute(
            update(SessionRecord)
            .where(SessionRecord.id == credentials.session_id)
            .values(csrf_token_hash=sha256_digest(stale_token))
        )
    assert (
        app.state.auth_runtime.csrf.get_token(credentials.session_token) == credentials.csrf_token
    )

    response = _logout(client, csrf=stale_token)

    _assert_error(response, 403, "csrf_invalid")
    assert response.headers.get("set-cookie") is None
    record = _session_record(app, credentials.session_id)
    assert record is not None and record.revoked_at is None


@pytest.mark.parametrize("origin", [None, "null", "https://unconfigured.example.test"])
def test_logout_rejects_missing_or_unconfigured_origin_without_clearing_cookie(
    logout_context, origin
):
    client, app, credentials, _user_id = logout_context

    response = _logout(client, origin=origin, csrf=credentials.csrf_token)

    _assert_error(response, 403, "origin_not_allowed")
    assert response.headers.get("set-cookie") is None
    record = _session_record(app, credentials.session_id)
    assert record is not None and record.revoked_at is None


def test_logout_accepts_each_exact_configured_origin(logout_context):
    client, _app, credentials, _user_id = logout_context

    response = _logout(client, origin=TEST_ORIGINS[1], csrf=credentials.csrf_token)

    assert response.status_code == 204


@pytest.mark.parametrize("failing_service", ["sessions", "csrf"])
def test_logout_maps_validation_and_csrf_database_failures_to_safe_503(
    logout_context, failing_service
):
    client, app, credentials, _user_id = logout_context

    def fail(*_args, **_kwargs):
        raise SQLAlchemyError("private database connection detail")

    service = getattr(app.state.auth_runtime, failing_service)
    method = "validate_session" if failing_service == "sessions" else "verify"
    setattr(service, method, fail)

    response = _logout(client, csrf=credentials.csrf_token)

    _assert_error(response, 503, "authentication_unavailable")
    assert "private database connection detail" not in response.text
    assert credentials.session_token not in response.text
    assert credentials.csrf_token not in response.text


def test_logout_maps_revocation_database_failure_to_safe_503(logout_context):
    client, app, credentials, _user_id = logout_context

    def fail(_raw_token: str) -> bool:
        raise SQLAlchemyError("private revocation detail")

    app.state.auth_runtime.sessions.revoke_session = fail
    response = _logout(client, csrf=credentials.csrf_token)

    _assert_error(response, 503, "authentication_unavailable")
    assert "private revocation detail" not in response.text
    assert response.headers.get("set-cookie") is None


def test_concurrent_revocation_is_success_and_repeated_logout_is_unauthenticated(
    logout_context,
):
    client, app, credentials, _user_id = logout_context
    original_revoke = app.state.auth_runtime.sessions.revoke_session

    def concurrent_revoke(raw_token: str) -> bool:
        original_revoke(raw_token)
        return False

    app.state.auth_runtime.sessions.revoke_session = concurrent_revoke
    response = _logout(client, csrf=credentials.csrf_token)
    assert response.status_code == 204
    assert response.content == b""

    repeated = _logout(client, csrf=credentials.csrf_token)
    _assert_error(repeated, 401, "unauthenticated")


def test_logout_cors_preflight_allows_only_configured_origin_post_and_csrf_header(
    logout_context,
):
    client, _app, _credentials, _user_id = logout_context
    allowed = client.options(
        "/auth/logout",
        headers={
            "Origin": TEST_ORIGINS[1],
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "X-CSRF-Token",
        },
    )
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == TEST_ORIGINS[1]
    assert allowed.headers["access-control-allow-credentials"] == "true"
    assert allowed.headers["access-control-allow-methods"] == "GET, POST"
    allowed_headers = {
        item.strip().lower() for item in allowed.headers["access-control-allow-headers"].split(",")
    }
    assert "x-csrf-token" in allowed_headers
    assert allowed.headers["access-control-allow-origin"] != "*"

    disallowed_origin = client.options(
        "/auth/logout",
        headers={
            "Origin": "https://unconfigured.example.test",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "X-CSRF-Token",
        },
    )
    assert disallowed_origin.status_code == 400
    assert "access-control-allow-origin" not in disallowed_origin.headers

    disallowed_header = client.options(
        "/auth/logout",
        headers={
            "Origin": TEST_ORIGINS[0],
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization",
        },
    )
    assert disallowed_header.status_code == 400

    disallowed_method = client.options(
        "/auth/logout",
        headers={
            "Origin": TEST_ORIGINS[0],
            "Access-Control-Request-Method": "DELETE",
            "Access-Control-Request-Headers": "X-CSRF-Token",
        },
    )
    assert disallowed_method.status_code == 400
