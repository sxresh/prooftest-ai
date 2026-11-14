"""Configuration and application-lifespan tests for auth runtime composition."""

from __future__ import annotations

import base64
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event

from backend.api.app import create_app
from backend.core.config import Settings, SettingsConfigurationError
from backend.security.tokens import (
    CSRFKeyRing,
    CSRFTokenManager,
    generate_token,
)

TEST_FERNET_KEY = base64.urlsafe_b64encode(b"f" * 32)
TEST_CSRF_KEY = base64.urlsafe_b64encode(b"c" * 32).rstrip(b"=").decode("ascii")
TEST_OLD_CSRF_KEY = base64.urlsafe_b64encode(b"o" * 32).rstrip(b"=").decode("ascii")


def _settings_mapping(**updates: str) -> dict[str, str]:
    values = {
        "DATABASE_URL": "sqlite+pysqlite:///:memory:",
        "GOOGLE_OIDC_CLIENT_ID": "runtime-test-client",
        "GOOGLE_OIDC_CLIENT_SECRET": "runtime-test-secret",
        "GOOGLE_OIDC_REDIRECT_URI": "https://app.example.test/auth/callback",
        "PROOFTEST_FRONTEND_ORIGINS": "https://app.example.test",
        "PROOFTEST_PKCE_FERNET_KEYS": TEST_FERNET_KEY.decode("ascii"),
        "PROOFTEST_CSRF_CURRENT_KEY_ID": "active",
        "PROOFTEST_CSRF_KEYS_JSON": json.dumps({"active": TEST_CSRF_KEY}),
        "PROOFTEST_CSRF_PREVIOUS_VALID_UNTIL_JSON": "{}",
    }
    values.update(updates)
    return values


def _settings(**updates: str) -> Settings:
    return Settings.from_mapping(_settings_mapping(**updates))


def test_persistent_keys_remain_usable_across_app_recreation() -> None:
    first = _settings()
    second = _settings()
    verifier = "v" * 43

    assert first.frontend_origins == ("https://app.example.test",)
    assert first.pkce_encryption_keys == second.pkce_encryption_keys
    apps = [create_app(settings=first), create_app(settings=second)]
    with TestClient(apps[0]), TestClient(apps[1]):
        first_cipher = apps[0].state.auth_runtime.oidc_transactions._verifier_cipher
        second_cipher = apps[1].state.auth_runtime.oidc_transactions._verifier_cipher
        encrypted = first_cipher.encrypt(verifier)
        assert second_cipher.decrypt(encrypted) == verifier


@pytest.mark.parametrize(
    "updates",
    [
        {"PROOFTEST_FRONTEND_ORIGINS": ""},
        {"PROOFTEST_FRONTEND_ORIGINS": "https://example.test/path"},
        {"PROOFTEST_FRONTEND_ORIGINS": "https://example.test:443"},
        {"PROOFTEST_FRONTEND_ORIGINS": "http://example.test"},
        {
            "PROOFTEST_ENVIRONMENT": "production",
            "PROOFTEST_FRONTEND_ORIGINS": "http://localhost:5173",
        },
        {"PROOFTEST_PKCE_FERNET_KEYS": "weak-key"},
        {"PROOFTEST_PKCE_FERNET_KEYS": ""},
        {"PROOFTEST_CSRF_CURRENT_KEY_ID": ""},
        {"PROOFTEST_CSRF_KEYS_JSON": ""},
        {"PROOFTEST_CSRF_KEYS_JSON": json.dumps({"active": "c2hvcnQ"})},
        {"PROOFTEST_CSRF_CURRENT_KEY_ID": "missing"},
        {"PROOFTEST_CSRF_PREVIOUS_VALID_UNTIL_JSON": "[]"},
    ],
)
def test_invalid_authentication_configuration_is_rejected(updates: dict[str, str]) -> None:
    with pytest.raises(SettingsConfigurationError):
        _settings(**updates)


def test_injected_settings_are_validated_before_startup() -> None:
    invalid = replace(_settings(), frontend_origins=("https://app.example.test/path",))
    with pytest.raises(SettingsConfigurationError):
        invalid.require_auth_runtime()


@pytest.mark.parametrize(
    ("field_name", "invalid_value"),
    [
        ("database_url", None),
        ("database_url", ""),
        ("database_url", "postgresql://user:private-secret@localhost:invalid/db"),
        ("database_url", "postgresql+unsupported://db.example.test/database"),
        ("google_oidc_client_id", None),
        ("google_oidc_client_id", "  "),
        ("google_oidc_client_secret", None),
        ("google_oidc_client_secret", "  "),
        ("google_oidc_redirect_uri", None),
        ("google_oidc_redirect_uri", "javascript:do-not-accept"),
    ],
)
def test_missing_or_malformed_runtime_values_fail_before_factories(
    field_name: str, invalid_value: str | None, caplog
) -> None:
    invalid_settings = replace(_settings(), **{field_name: invalid_value})
    factory_calls: list[str] = []
    app = create_app(
        settings=invalid_settings,
        database_engine_factory=lambda _settings: factory_calls.append("database"),  # type: ignore[arg-type]
        provider_factory=lambda _settings, _transport: factory_calls.append("provider"),  # type: ignore[arg-type]
    )

    with pytest.raises(SettingsConfigurationError) as error:
        with TestClient(app):
            pass

    assert factory_calls == []
    assert "private-secret" not in str(error.value)
    assert "private-secret" not in caplog.text


def test_valid_development_database_and_google_settings_pass_runtime_validation() -> None:
    settings = _settings()
    settings.require_auth_runtime()
    assert settings.database_url == "sqlite+pysqlite:///:memory:"


def test_valid_production_postgresql_and_https_origin_pass_runtime_validation() -> None:
    settings = _settings(
        PROOFTEST_ENVIRONMENT="production",
        PROOFTEST_FRONTEND_ORIGINS="https://app.example.test",
        DATABASE_URL="postgresql+psycopg://db.example.test/prooftest",
    )
    settings.require_auth_runtime()


def test_csrf_active_and_previous_key_overlap_is_loaded() -> None:
    expiry = (datetime.now(UTC) + timedelta(hours=6)).isoformat()
    settings = _settings(
        PROOFTEST_CSRF_KEYS_JSON=json.dumps(
            {"active": TEST_CSRF_KEY, "previous": TEST_OLD_CSRF_KEY}
        ),
        PROOFTEST_CSRF_PREVIOUS_VALID_UNTIL_JSON=json.dumps({"previous": expiry}),
    )
    assert settings.csrf_key_ring is not None
    manager = CSRFTokenManager(settings.csrf_key_ring)
    session_token = generate_token()
    old_ring = CSRFKeyRing(
        current_key_id="previous",
        keys={"previous": base64.urlsafe_b64decode(TEST_OLD_CSRF_KEY + "=")},
        previous_valid_until={},
    )
    previous_token = CSRFTokenManager(old_ring).issue(session_token)
    assert manager.validate(session_token, previous_token, now=datetime.now(UTC)) == "previous"


def test_csrf_previous_key_overlap_cannot_exceed_twelve_hours() -> None:
    expiry = (datetime.now(UTC) + timedelta(hours=13)).isoformat()
    with pytest.raises(SettingsConfigurationError, match="cannot exceed 12 hours"):
        _settings(
            PROOFTEST_CSRF_KEYS_JSON=json.dumps(
                {"active": TEST_CSRF_KEY, "previous": TEST_OLD_CSRF_KEY}
            ),
            PROOFTEST_CSRF_PREVIOUS_VALID_UNTIL_JSON=json.dumps({"previous": expiry}),
        )


def test_settings_and_key_ring_representations_redact_key_material() -> None:
    settings = _settings()
    assert TEST_FERNET_KEY.decode("ascii") not in repr(settings)
    assert TEST_CSRF_KEY not in repr(settings)
    assert settings.csrf_key_ring is not None
    assert b"c" * 32 not in repr(settings.csrf_key_ring).encode()


def test_invalid_configuration_errors_and_logs_do_not_include_supplied_secrets(caplog) -> None:
    unsafe_value = "do-not-print-this-key"
    with pytest.raises(SettingsConfigurationError) as error:
        _settings(PROOFTEST_PKCE_FERNET_KEYS=unsafe_value)
    assert unsafe_value not in str(error.value)
    assert unsafe_value not in caplog.text


def test_app_construction_does_not_load_settings_or_create_resources() -> None:
    calls: list[str] = []

    def settings_loader() -> Settings:
        calls.append("settings")
        raise AssertionError("settings load should be deferred until lifespan startup")

    app = create_app(settings_loader=settings_loader)
    assert app.title == "ProofTest AI API"
    assert calls == []


def test_missing_programmatic_auth_configuration_fails_before_resources() -> None:
    calls: list[str] = []
    app = create_app(
        settings=Settings(),
        database_engine_factory=lambda _settings: calls.append("engine"),  # type: ignore[arg-type]
        provider_factory=lambda _settings, _transport: calls.append("provider"),  # type: ignore[arg-type]
    )
    with pytest.raises(SettingsConfigurationError, match="configuration is incomplete"):
        with TestClient(app):
            pass
    assert calls == []


class TrackedTransport(httpx.MockTransport):
    def __init__(self) -> None:
        super().__init__(self._handle)
        self.requests = 0
        self.was_closed = False

    def _handle(self, _request: httpx.Request) -> httpx.Response:
        self.requests += 1
        raise AssertionError("runtime startup must not make a Google request")

    def close(self) -> None:
        self.was_closed = True
        super().close()


def test_lifespan_wires_injected_services_and_cleans_resources() -> None:
    settings = _settings()
    engine = create_engine(settings.database_url)
    connections: list[object] = []
    event.listen(engine, "connect", lambda *_args: connections.append(object()))
    original_dispose = engine.dispose
    disposed = False

    def tracked_dispose() -> None:
        nonlocal disposed
        disposed = True
        original_dispose()

    engine.dispose = tracked_dispose  # type: ignore[method-assign]
    transport = TrackedTransport()
    engine_calls: list[Settings] = []

    def engine_factory(received: Settings):
        engine_calls.append(received)
        return engine

    app = create_app(
        settings=settings,
        database_engine_factory=engine_factory,
        provider_transport=transport,
    )
    assert engine_calls == []
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        runtime = app.state.auth_runtime
        assert runtime.database_engine is engine
        assert runtime.google_oidc is not None
        assert runtime.oidc_transactions is not None
        assert runtime.sessions is not None
        assert runtime.csrf is not None
        assert engine_calls == [settings]
        assert transport.requests == 0
        assert connections == []

    assert app.state.auth_runtime is None
    assert transport.was_closed
    assert disposed


def test_partial_startup_failure_disposes_created_engine() -> None:
    settings = _settings()
    engine = create_engine(settings.database_url)
    original_dispose = engine.dispose
    disposed = False

    def tracked_dispose() -> None:
        nonlocal disposed
        disposed = True
        original_dispose()

    engine.dispose = tracked_dispose  # type: ignore[method-assign]

    def fail_provider(_settings: Settings, _transport: httpx.BaseTransport | None):
        raise RuntimeError("safe test failure")

    app = create_app(
        settings=settings,
        database_engine_factory=lambda _settings: engine,
        provider_factory=fail_provider,
    )
    with pytest.raises(RuntimeError, match="safe test failure"):
        with TestClient(app):
            pass
    assert disposed


def test_runtime_dependency_injection_is_isolated_between_apps() -> None:
    apps = []
    engines = []
    transports = []
    for _ in range(2):
        settings = _settings()
        engine = create_engine(settings.database_url)
        transport = TrackedTransport()
        app = create_app(
            settings=settings,
            database_engine_factory=lambda _settings, created_engine=engine: created_engine,
            provider_transport=transport,
        )
        apps.append(app)
        engines.append(engine)
        transports.append(transport)

    assert apps[0] is not apps[1]
    with TestClient(apps[0]) as first, TestClient(apps[1]) as second:
        assert first.get("/health").status_code == 200
        assert second.get("/health").status_code == 200
        assert (
            apps[0].state.auth_runtime.database_engine
            is not apps[1].state.auth_runtime.database_engine
        )
        assert apps[0].state.auth_runtime.google_oidc is not apps[1].state.auth_runtime.google_oidc
    assert all(transport.was_closed for transport in transports)
