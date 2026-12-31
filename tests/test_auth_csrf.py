"""API tests for authenticated session validation and CSRF bootstrap."""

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
from backend.api.dependencies import (
    SESSION_COOKIE_NAME,
    AuthenticatedPrincipal,
    get_authenticated_principal,
)
from backend.core.config import Settings
from backend.persistence.models import Session as SessionRecord
from backend.persistence.models import User
from backend.security.tokens import (
    CSRFKeyRing,
    CSRFTokenManager,
    sha256_digest,
)

TEST_ORIGINS = ("https://app.example.test", "https://alternate.example.test")
TEST_FERNET_KEY = base64.urlsafe_b64encode(b"f" * 32)


@pytest.fixture
def csrf_context():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    User.__table__.create(engine)
    SessionRecord.__table__.create(engine)
    previous_expiry = datetime.now(UTC) + timedelta(hours=6)
    csrf_ring = CSRFKeyRing(
        "active",
        {"active": b"a" * 32, "previous": b"p" * 32},
        {"previous": previous_expiry},
    )
    settings = Settings(
        database_url="sqlite+pysqlite:///:memory:",
        google_oidc_client_id="csrf-test-client.apps.googleusercontent.com",
        google_oidc_client_secret="csrf-test-secret",
        google_oidc_redirect_uri=f"{TEST_ORIGINS[0]}/auth/callback",
        frontend_origins=TEST_ORIGINS,
        pkce_encryption_keys=(TEST_FERNET_KEY,),
        csrf_key_ring=csrf_ring,
    )
    app = create_app(
        settings=settings,
        database_engine_factory=lambda _settings: engine,
        provider_transport=httpx.MockTransport(lambda _request: httpx.Response(404)),
    )
    with TestClient(app, base_url=f"{TEST_ORIGINS[0]}/") as client:
        runtime = app.state.auth_runtime
        with runtime.session_factory.begin() as db:
            user = User(oidc_issuer="https://issuer.example", oidc_subject="csrf-subject")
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


def _error(response: httpx.Response, status_code: int, code: str) -> None:
    assert response.status_code == status_code
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "request_id"}
    assert body["error"]["code"] == code
    UUID(body["error"]["request_id"])


def _get_csrf(client: TestClient, origin: str | None = TEST_ORIGINS[0]):
    headers = {"Origin": origin} if origin is not None else {}
    return client.get("/auth/csrf", headers=headers)


def test_csrf_bootstrap_returns_token_without_extending_session(csrf_context):
    client, app, credentials, user_id = csrf_context
    with app.state.auth_runtime.session_factory() as db:
        before = db.scalar(select(SessionRecord).where(SessionRecord.user_id == user_id))
        assert before is not None
        original_expiry = before.expires_at

    response = _get_csrf(client)

    assert response.status_code == 200
    assert set(response.json()) == {"csrf_token"}
    assert response.json()["csrf_token"] == credentials.csrf_token
    assert credentials.session_token not in response.text
    assert response.headers["cache-control"] == "no-store, private"
    assert response.headers["pragma"] == "no-cache"
    assert "cookie" in {value.strip().lower() for value in response.headers["vary"].split(",")}
    assert response.headers["access-control-allow-origin"] == TEST_ORIGINS[0]
    assert response.headers["access-control-allow-credentials"] == "true"
    assert response.headers["access-control-allow-origin"] != "*"

    with app.state.auth_runtime.session_factory() as db:
        after = db.scalar(select(SessionRecord).where(SessionRecord.user_id == user_id))
        assert after is not None
        assert after.expires_at == original_expiry


@pytest.mark.parametrize("cookie_value", ["", "not-a-session-token", "x" * 44])
def test_csrf_bootstrap_rejects_empty_and_malformed_session_cookies(csrf_context, cookie_value):
    client, _app, _credentials, _user_id = csrf_context
    client.cookies.set(
        SESSION_COOKIE_NAME,
        cookie_value,
        domain="app.example.test",
        path="/",
    )

    _error(_get_csrf(client), 401, "unauthenticated")


def test_csrf_bootstrap_rejects_missing_session_cookie(csrf_context):
    client, _app, _credentials, _user_id = csrf_context
    client.cookies.clear()

    _error(_get_csrf(client), 401, "unauthenticated")


@pytest.mark.parametrize("session_state", ["expired", "revoked"])
def test_csrf_bootstrap_rejects_expired_and_revoked_sessions(csrf_context, session_state):
    client, app, credentials, _user_id = csrf_context
    now = datetime.now(UTC)
    values = (
        {"created_at": now - timedelta(hours=1), "expires_at": now - timedelta(seconds=1)}
        if session_state == "expired"
        else {"revoked_at": now}
    )
    with app.state.auth_runtime.session_factory.begin() as db:
        db.execute(
            update(SessionRecord).where(SessionRecord.id == credentials.session_id).values(**values)
        )

    _error(_get_csrf(client), 401, "unauthenticated")


@pytest.mark.parametrize("origin", [None, "null", "https://app.example.test.attacker.test"])
def test_csrf_bootstrap_rejects_missing_malformed_and_unconfigured_origins(csrf_context, origin):
    client, _app, _credentials, _user_id = csrf_context

    _error(_get_csrf(client, origin), 403, "origin_not_allowed")


def test_csrf_bootstrap_accepts_each_exact_configured_origin(csrf_context):
    client, _app, _credentials, _user_id = csrf_context

    response = _get_csrf(client, TEST_ORIGINS[1])

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == TEST_ORIGINS[1]
    assert response.headers["access-control-allow-credentials"] == "true"


def test_cors_preflight_uses_exact_credentialed_origin_allowlist(csrf_context):
    client, app, _credentials, _user_id = csrf_context
    assert app.state.auth_runtime.frontend_origins == TEST_ORIGINS

    allowed = client.options(
        "/auth/csrf",
        headers={
            "Origin": TEST_ORIGINS[1],
            "Access-Control-Request-Method": "GET",
        },
    )
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == TEST_ORIGINS[1]
    assert allowed.headers["access-control-allow-credentials"] == "true"
    assert allowed.headers["access-control-allow-origin"] != "*"

    rejected = client.options(
        "/auth/csrf",
        headers={
            "Origin": "https://unconfigured.example.test",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert rejected.status_code == 400
    assert "access-control-allow-origin" not in rejected.headers


def test_csrf_bootstrap_rotates_previous_key_hash_to_active_key(csrf_context):
    client, app, credentials, _user_id = csrf_context
    old_ring = CSRFKeyRing("previous", {"previous": b"p" * 32}, {})
    old_token = CSRFTokenManager(old_ring).issue(credentials.session_token)
    with app.state.auth_runtime.session_factory.begin() as db:
        db.execute(
            update(SessionRecord)
            .where(SessionRecord.id == credentials.session_id)
            .values(csrf_token_hash=sha256_digest(old_token))
        )

    response = _get_csrf(client)

    assert response.status_code == 200
    active_token = response.json()["csrf_token"]
    assert active_token == credentials.csrf_token
    with app.state.auth_runtime.session_factory() as db:
        record = db.get(SessionRecord, credentials.session_id)
        assert record is not None
        assert record.csrf_token_hash == sha256_digest(active_token)


def test_csrf_bootstrap_fails_closed_when_rotation_cannot_return_a_token(csrf_context):
    client, app, _credentials, _user_id = csrf_context
    app.state.auth_runtime.csrf.get_token = lambda _raw: None

    _error(_get_csrf(client), 401, "unauthenticated")


@pytest.mark.parametrize("failing_service", ["sessions", "csrf"])
def test_csrf_bootstrap_maps_database_failure_to_safe_503(csrf_context, failing_service):
    client, app, _credentials, _user_id = csrf_context

    def fail(_raw_token: str, **_kwargs):
        raise SQLAlchemyError("private database connection detail")

    service = getattr(app.state.auth_runtime, failing_service)
    method = "validate_session" if failing_service == "sessions" else "get_token"
    setattr(service, method, fail)

    response = _get_csrf(client)

    _error(response, 503, "authentication_unavailable")
    assert "private database connection detail" not in response.text
    assert response.headers["cache-control"] == "no-store, private"


def test_principal_dependency_exposes_only_user_id(csrf_context):
    client, app, credentials, user_id = csrf_context
    from fastapi import Depends

    @app.get("/test-principal")
    def protected(principal: AuthenticatedPrincipal = Depends(get_authenticated_principal)):
        return {"user_id": str(principal.user_id), "fields": list(principal.__dataclass_fields__)}

    response = client.get("/test-principal")
    assert response.status_code == 200
    assert response.json() == {"user_id": str(user_id), "fields": ["user_id"]}
    assert credentials.session_token not in response.text


def test_device_profile_key_requires_session_and_omits_identity(csrf_context):
    client, app, credentials, user_id = csrf_context
    response = client.get("/auth/profile-key")
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    assert set(response.json()) == {"key", "google"}
    assert response.json()["google"] == {}
    assert len(bytes.fromhex(response.json()["key"])) == 32
    assert str(user_id) not in response.text
    assert client.get("/auth/profile-key").json() == response.json()
    client.cookies.clear()
    assert client.get("/auth/profile-key").status_code == 401


def test_profile_display_is_scoped_to_session_and_expires(monkeypatch):
    from backend.security import session_profiles

    monkeypatch.setattr(session_profiles, "monotonic", lambda: 1)
    profiles = session_profiles.SessionProfiles()
    profiles.put("session-a", "Alice", "alice@example.test")
    profiles.put("session-b", "Bob", "")
    assert profiles.get("session-a")["name"] == "Alice"
    assert profiles.get("session-c") == {}
    profiles.remove("session-a")
    assert profiles.get("session-a") == {}
    assert profiles.get("session-b")["name"] == "Bob"
    monkeypatch.setattr(session_profiles, "monotonic", lambda: 86401)
    profiles.purge_expired()
    assert profiles.get("session-b") == {}
