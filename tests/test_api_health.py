"""Tests for the initial FastAPI health endpoint."""

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.core.config import Settings
from backend.security.tokens import CSRFKeyRing

TEST_SETTINGS = Settings(
    database_url="sqlite+pysqlite:///:memory:",
    google_oidc_client_id="health-test-client",
    google_oidc_client_secret="health-test-secret",
    google_oidc_redirect_uri="https://app.example.test/auth/callback",
    frontend_origins=("https://app.example.test",),
    pkce_encryption_keys=(b"MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=",),
    csrf_key_ring=CSRFKeyRing("active", {"active": b"h" * 32}, {}),
)


def test_health_returns_structured_ok_response() -> None:
    with TestClient(create_app(settings=TEST_SETTINGS)) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
