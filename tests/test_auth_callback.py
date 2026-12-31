"""API tests for the Google OIDC callback and session issuance."""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from http.cookies import SimpleCookie

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import StaticPool

from backend.api.app import create_app
from backend.core.config import Settings
from backend.persistence.models import OIDCLoginTransaction, User
from backend.persistence.models import Session as SessionRecord
from backend.security.google_oidc import (
    AUTHORIZATION_ENDPOINT,
    CANONICAL_ISSUER,
    DISCOVERY_URL,
    JWKS_ENDPOINT,
    TOKEN_ENDPOINT,
)
from backend.security.oidc_transactions import OIDCTransactionCredentials
from backend.security.tokens import CSRFKeyRing, sha256_digest

TEST_CLIENT_ID = "callback-test-client.apps.googleusercontent.com"
TEST_CLIENT_SECRET = "callback-test-secret"
TEST_ORIGIN = "https://app.example.test"
TEST_REDIRECT_URI = f"{TEST_ORIGIN}/auth/callback"
TEST_FERNET_KEY = base64.urlsafe_b64encode(b"f" * 32)
TEST_KID = "callback-test-key"


def _b64url_integer(value: int) -> str:
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _settings() -> Settings:
    return Settings(
        database_url="sqlite+pysqlite:///:memory:",
        google_oidc_client_id=TEST_CLIENT_ID,
        google_oidc_client_secret=TEST_CLIENT_SECRET,
        google_oidc_redirect_uri=TEST_REDIRECT_URI,
        frontend_origins=(TEST_ORIGIN,),
        pkce_encryption_keys=(TEST_FERNET_KEY,),
        csrf_key_ring=CSRFKeyRing("active", {"active": b"c" * 32}, {}),
    )


@pytest.fixture
def callback_context():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    User.__table__.create(engine)
    OIDCLoginTransaction.__table__.create(engine)
    SessionRecord.__table__.create(engine)

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_numbers = private_key.public_key().public_numbers()
    jwk = {
        "kty": "RSA",
        "kid": TEST_KID,
        "use": "sig",
        "alg": "RS256",
        "n": _b64url_integer(public_numbers.n),
        "e": _b64url_integer(public_numbers.e),
    }
    state: dict[str, object] = {
        "nonce": "",
        "token_status": 200,
        "invalid_nonce": False,
        "exchange_calls": 0,
        "jwks_calls": 0,
    }
    discovery = {
        "issuer": CANONICAL_ISSUER,
        "authorization_endpoint": AUTHORIZATION_ENDPOINT,
        "token_endpoint": TOKEN_ENDPOINT,
        "jwks_uri": JWKS_ENDPOINT,
        "response_types_supported": ["code"],
        "scopes_supported": ["openid"],
        "id_token_signing_alg_values_supported": ["RS256"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["client_secret_post"],
    }

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url == httpx.URL(DISCOVERY_URL):
            return httpx.Response(200, json=discovery)
        if request.url == httpx.URL(TOKEN_ENDPOINT):
            state["exchange_calls"] = int(state["exchange_calls"]) + 1
            token_status = int(state["token_status"])
            if token_status != 200:
                return httpx.Response(token_status, json={"error": "private-provider-detail"})
            now = datetime.now(UTC)
            token_nonce = str(state["nonce"])
            if state["invalid_nonce"]:
                token_nonce = f"wrong-{token_nonce}"
            encoded_token = jwt.encode(
                {
                    "iss": CANONICAL_ISSUER,
                    "sub": "verified-google-subject",
                    "name": "Test Person",
                    "email": "person@example.test",
                    "email_verified": True,
                    "aud": TEST_CLIENT_ID,
                    "exp": now + timedelta(minutes=5),
                    "iat": now,
                    "nonce": token_nonce,
                },
                private_key,
                algorithm="RS256",
                headers={"kid": TEST_KID},
            )
            return httpx.Response(200, json={"id_token": encoded_token})
        if request.url == httpx.URL(JWKS_ENDPOINT):
            state["jwks_calls"] = int(state["jwks_calls"]) + 1
            return httpx.Response(
                200, json={"keys": [jwk]}, headers={"Cache-Control": "max-age=300"}
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handle)
    app = create_app(
        settings=_settings(),
        database_engine_factory=lambda _settings: engine,
        provider_transport=transport,
    )
    with TestClient(app, base_url=f"{TEST_ORIGIN}/") as client:
        yield client, app, state


def _capture_transaction(app) -> dict[str, OIDCTransactionCredentials]:
    captured: dict[str, OIDCTransactionCredentials] = {}
    service = app.state.auth_runtime.oidc_transactions
    original_create = service.create_transaction

    def create_and_capture() -> OIDCTransactionCredentials:
        credentials = original_create()
        captured["credentials"] = credentials
        return credentials

    service.create_transaction = create_and_capture
    return captured


def _begin_login(client: TestClient, app, state: dict[str, object]):
    captured = _capture_transaction(app)
    response = client.get("/auth/login", follow_redirects=False)
    assert response.status_code == 302
    credentials = captured["credentials"]
    state["nonce"] = credentials.nonce
    return credentials


def _cookie(response: httpx.Response, name: str):
    parsed = SimpleCookie()
    for header in response.headers.get_list("set-cookie"):
        parsed.load(header)
    return parsed[name]


def test_callback_verifies_identity_creates_session_and_redirects_to_app(
    callback_context,
):
    client, app, provider_state = callback_context
    credentials = _begin_login(client, app, provider_state)
    before = datetime.now(UTC)

    response = client.get(
        "/auth/callback",
        params={"state": credentials.state, "code": "test-authorization-code"},
        follow_redirects=False,
    )

    assert response.status_code == 302
    assert response.headers["location"] == f"{TEST_ORIGIN}/app"
    session_cookie = _cookie(response, "__Host-pt_session")
    assert session_cookie.value
    assert client.get("/auth/profile-key").json()["google"] == {
        "name": "Test Person",
        "email": "person@example.test",
    }
    assert session_cookie["secure"]
    assert session_cookie["httponly"]
    assert session_cookie["samesite"].lower() == "lax"
    assert session_cookie["path"] == "/"
    assert session_cookie["domain"] == ""
    assert (
        11 * 60 * 60 + 58 * 60
        <= (parsedate_to_datetime(session_cookie["expires"]) - before).total_seconds()
        <= 12 * 60 * 60 + 1
    )

    binding_cookie = _cookie(response, credentials.browser_binding_cookie_name)
    assert binding_cookie.value == ""
    assert int(binding_cookie["max-age"]) == 0
    assert binding_cookie["path"] == "/"
    assert binding_cookie["secure"]
    assert binding_cookie["httponly"]
    assert binding_cookie["samesite"].lower() == "lax"

    with app.state.auth_runtime.session_factory() as db:
        user = db.scalar(
            select(User).where(
                User.oidc_issuer == CANONICAL_ISSUER,
                User.oidc_subject == "verified-google-subject",
            )
        )
        assert user is not None
        stored_session = db.scalar(select(SessionRecord).where(SessionRecord.user_id == user.id))
        assert stored_session is not None
        assert stored_session.token_hash == sha256_digest(session_cookie.value)
        assert session_cookie.value.encode("ascii") != stored_session.token_hash
        assert int(provider_state["exchange_calls"]) == 1

    csrf_response = client.get("/auth/csrf", headers={"Origin": TEST_ORIGIN})
    assert csrf_response.status_code == 200
    assert set(csrf_response.json()) == {"csrf_token"}
    assert csrf_response.headers["cache-control"] == "no-store, private"


def test_callback_rejects_missing_and_invalid_state(callback_context):
    client, _app, _provider_state = callback_context

    missing = client.get("/auth/callback", follow_redirects=False)
    invalid = client.get("/auth/callback", params={"state": "invalid"}, follow_redirects=False)

    for response in (missing, invalid):
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "invalid_authentication_request"
        assert set(response.json()["error"]) == {"code", "message", "request_id"}


def test_callback_rejects_missing_and_mismatched_binding_cookie(callback_context):
    client, app, provider_state = callback_context
    credentials = _begin_login(client, app, provider_state)
    client.cookies.clear()
    missing = client.get(
        "/auth/callback",
        params={"state": credentials.state, "code": "code"},
        follow_redirects=False,
    )
    assert missing.status_code == 400
    assert _cookie(missing, credentials.browser_binding_cookie_name)["max-age"] == "0"

    client.cookies.set(
        credentials.browser_binding_cookie_name,
        "x" * 43,
        domain="app.example.test",
        path="/",
    )
    mismatched = client.get(
        "/auth/callback",
        params={"state": credentials.state, "code": "code"},
        follow_redirects=False,
    )
    assert mismatched.status_code == 400


def test_callback_rejects_expired_and_replayed_transactions(callback_context):
    client, app, provider_state = callback_context
    credentials = _begin_login(client, app, provider_state)
    now = datetime.now(UTC)
    with app.state.auth_runtime.session_factory.begin() as db:
        db.execute(
            update(OIDCLoginTransaction)
            .where(OIDCLoginTransaction.id == credentials.transaction_id)
            .values(
                created_at=now - timedelta(minutes=20),
                expires_at=now - timedelta(minutes=10),
            )
        )
    expired = client.get(
        "/auth/callback",
        params={"state": credentials.state, "code": "code"},
        follow_redirects=False,
    )
    assert expired.status_code == 400

    client.cookies.clear()
    replay_credentials = _begin_login(client, app, provider_state)
    first = client.get(
        "/auth/callback",
        params={"state": replay_credentials.state, "code": "code"},
        follow_redirects=False,
    )
    assert first.status_code == 302
    client.cookies.set(
        replay_credentials.browser_binding_cookie_name,
        replay_credentials.browser_binding_value,
        domain="app.example.test",
        path="/",
    )
    replay = client.get(
        "/auth/callback",
        params={"state": replay_credentials.state, "code": "code"},
        follow_redirects=False,
    )
    assert replay.status_code == 400


def test_google_authorization_denial_uses_fixed_failure_redirect(callback_context):
    client, app, provider_state = callback_context
    credentials = _begin_login(client, app, provider_state)

    response = client.get(
        "/auth/callback",
        params={
            "state": credentials.state,
            "error": "access_denied",
            "error_description": "do-not-reflect-this",
        },
        follow_redirects=False,
    )

    assert response.status_code == 302
    assert response.headers["location"] == f"{TEST_ORIGIN}/?auth=failed"
    assert "access_denied" not in response.headers["location"]
    assert "do-not-reflect-this" not in response.headers["location"]
    assert int(provider_state["exchange_calls"]) == 0
    assert _cookie(response, credentials.browser_binding_cookie_name)["max-age"] == "0"


@pytest.mark.parametrize(
    ("provider_state_changes", "expected_status"),
    [({"token_status": 503}, 502), ({"invalid_nonce": True}, 502)],
    ids=["exchange-failure", "invalid-id-token"],
)
def test_provider_failures_return_safe_error_and_clear_transaction_cookie(
    callback_context, provider_state_changes, expected_status
):
    client, app, provider_state = callback_context
    credentials = _begin_login(client, app, provider_state)
    provider_state.update(provider_state_changes)

    response = client.get(
        "/auth/callback",
        params={"state": credentials.state, "code": "code"},
        follow_redirects=False,
    )

    assert response.status_code == expected_status
    assert response.json()["error"]["code"] == "authentication_provider_failed"
    assert response.json()["error"]["message"] == "Authentication could not be completed."
    assert set(response.json()["error"]) == {"code", "message", "request_id"}
    assert "private-provider-detail" not in response.text
    assert _cookie(response, credentials.browser_binding_cookie_name)["max-age"] == "0"


def test_database_failure_returns_safe_503_and_clears_transaction_cookie(callback_context):
    client, app, provider_state = callback_context
    credentials = _begin_login(client, app, provider_state)

    def fail_identity(_issuer: str, _subject: str):
        raise SQLAlchemyError("private database URL")

    app.state.auth_runtime.identities.get_or_create_user_id = fail_identity
    response = client.get(
        "/auth/callback",
        params={"state": credentials.state, "code": "code"},
        follow_redirects=False,
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "authentication_unavailable"
    assert response.json()["error"]["message"] == "Authentication is temporarily unavailable."
    assert "private database URL" not in response.text
    assert _cookie(response, credentials.browser_binding_cookie_name)["max-age"] == "0"


def test_callback_does_not_accept_caller_redirect_parameters(callback_context):
    client, app, provider_state = callback_context
    credentials = _begin_login(client, app, provider_state)

    response = client.get(
        "/auth/callback",
        params={
            "state": credentials.state,
            "code": "code",
            "return_url": "https://attacker.example/",
            "redirect_uri": "https://attacker.example/",
        },
        follow_redirects=False,
    )

    assert response.status_code == 302
    assert response.headers["location"] == f"{TEST_ORIGIN}/app"
    assert "attacker.example" not in response.headers["location"]
