"""API tests for Google OIDC login initiation."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import StaticPool

from backend.api.app import create_app
from backend.core.config import Settings
from backend.persistence.models import OIDCLoginTransaction
from backend.security.google_oidc import (
    AUTHORIZATION_ENDPOINT,
    CANONICAL_ISSUER,
    DISCOVERY_URL,
    JWKS_ENDPOINT,
    TOKEN_ENDPOINT,
    GoogleOIDCError,
)
from backend.security.oidc_transactions import OIDCTransactionCredentials
from backend.security.tokens import CSRFKeyRing

TEST_CLIENT_ID = "login-test-client.apps.googleusercontent.com"
TEST_CLIENT_SECRET = "login-test-secret"
TEST_REDIRECT_URI = "https://app.example.test/auth/callback"
TEST_FERNET_KEY = base64.urlsafe_b64encode(b"f" * 32)


def _settings() -> Settings:
    return Settings(
        database_url="sqlite+pysqlite:///:memory:",
        google_oidc_client_id=TEST_CLIENT_ID,
        google_oidc_client_secret=TEST_CLIENT_SECRET,
        google_oidc_redirect_uri=TEST_REDIRECT_URI,
        frontend_origins=("https://app.example.test",),
        pkce_encryption_keys=(TEST_FERNET_KEY,),
        csrf_key_ring=CSRFKeyRing("active", {"active": b"c" * 32}, {}),
    )


@pytest.fixture
def login_context():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    OIDCLoginTransaction.__table__.create(engine)
    provider_state = {"discovery_status": 200}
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
            return httpx.Response(provider_state["discovery_status"], json=discovery)
        return httpx.Response(404)

    transport = httpx.MockTransport(handle)
    app = create_app(
        settings=_settings(),
        database_engine_factory=lambda _settings: engine,
        provider_transport=transport,
    )
    with TestClient(app) as client:
        yield client, app, provider_state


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


def _parse_cookie(response: httpx.Response, name: str):
    parsed = SimpleCookie()
    for header in response.headers.get_list("set-cookie"):
        parsed.load(header)
    return parsed[name]


def test_login_redirects_with_transaction_values_and_secure_binding_cookie(login_context):
    client, app, _provider_state = login_context
    captured = _capture_transaction(app)
    before = datetime.now(UTC)

    response = client.get("/auth/login", follow_redirects=False)

    assert response.status_code == 302
    credentials = captured["credentials"]
    location = response.headers["location"]
    parsed_url = urlsplit(location)
    parameters = parse_qs(parsed_url.query)
    assert f"{parsed_url.scheme}://{parsed_url.netloc}{parsed_url.path}" == AUTHORIZATION_ENDPOINT
    assert parameters["state"] == [credentials.state]
    assert parameters["nonce"] == [credentials.nonce]
    assert parameters["code_challenge"] == [credentials.pkce_challenge]
    assert parameters["code_challenge_method"] == ["S256"]
    assert parameters["scope"] == ["openid email profile"]
    assert parameters["redirect_uri"] == [TEST_REDIRECT_URI]
    assert parameters["client_id"] == [TEST_CLIENT_ID]
    assert credentials.browser_binding_value not in location

    cookie = _parse_cookie(response, credentials.browser_binding_cookie_name)
    assert cookie.value == credentials.browser_binding_value
    assert cookie["secure"]
    assert cookie["httponly"]
    assert cookie["samesite"].lower() == "lax"
    assert cookie["path"] == "/"
    assert cookie["domain"] == ""
    cookie_expiry = parsedate_to_datetime(cookie["expires"])
    assert cookie_expiry == credentials.expires_at.replace(microsecond=0)
    assert 9 * 60 <= (credentials.expires_at - before).total_seconds() <= 10 * 60 + 1


def test_login_ignores_caller_supplied_return_url(login_context):
    client, _app, _provider_state = login_context

    response = client.get(
        "/auth/login",
        params={"return_url": "https://attacker.example/redirect"},
        follow_redirects=False,
    )

    assert response.status_code == 302
    assert urlsplit(response.headers["location"]).hostname == "accounts.google.com"
    assert "attacker.example" not in response.headers["location"]


def test_provider_failure_returns_safe_503_without_cookie(login_context):
    client, _app, provider_state = login_context
    provider_state["discovery_status"] = 503

    response = client.get("/auth/login", follow_redirects=False)

    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "code": "authentication_unavailable",
            "message": "Authentication is temporarily unavailable.",
            "request_id": response.json()["error"]["request_id"],
        }
    }
    UUID(response.json()["error"]["request_id"])
    assert response.headers.get_list("set-cookie") == []
    assert TEST_CLIENT_SECRET not in response.text


def test_transaction_creation_failure_returns_safe_503_without_cookie(login_context):
    client, app, _provider_state = login_context

    def fail_creation() -> OIDCTransactionCredentials:
        raise SQLAlchemyError("database connection details must not escape")

    app.state.auth_runtime.oidc_transactions.create_transaction = fail_creation
    response = client.get("/auth/login", follow_redirects=False)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "authentication_unavailable"
    assert response.json()["error"]["message"] == "Authentication is temporarily unavailable."
    UUID(response.json()["error"]["request_id"])
    assert set(response.json()["error"]) == {"code", "message", "request_id"}
    assert response.headers.get_list("set-cookie") == []
    assert "database connection details" not in response.text


def test_authorization_url_failure_does_not_set_binding_cookie(login_context):
    client, app, _provider_state = login_context

    def fail_url(_credentials: OIDCTransactionCredentials) -> str:
        raise GoogleOIDCError("provider response details must not escape")

    app.state.auth_runtime.google_oidc.build_authorization_url = fail_url
    response = client.get("/auth/login", follow_redirects=False)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "authentication_unavailable"
    assert response.headers.get_list("set-cookie") == []
    assert "provider response details" not in response.text
