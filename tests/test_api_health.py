"""Tests for the initial FastAPI health endpoint."""

from fastapi.testclient import TestClient

from backend.api.app import app


def test_health_returns_structured_ok_response() -> None:
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
