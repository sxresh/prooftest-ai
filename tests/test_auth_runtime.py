"""Configuration and application-lifespan tests for auth runtime composition."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event

import backend.api.app as app_module
from backend.api.app import (
    _retention_cleanup_loop,
    _run_bounded_retention_operation,
    _run_retention_cleanup_cycle,
    create_app,
)
from backend.core.config import (
    DEFAULT_RETENTION_CLEANUP_BATCH_SIZE,
    DEFAULT_RETENTION_CLEANUP_INTERVAL_SECONDS,
    MAX_RETENTION_CLEANUP_BATCH_SIZE,
    MAX_RETENTION_CLEANUP_INTERVAL_SECONDS,
    MIN_RETENTION_CLEANUP_INTERVAL_SECONDS,
    Settings,
    SettingsConfigurationError,
)
from backend.persistence.database import DatabaseConnectionError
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
        {"PROOFTEST_RETENTION_CLEANUP_INTERVAL_SECONDS": "not-an-integer"},
        {"PROOFTEST_RETENTION_CLEANUP_INTERVAL_SECONDS": "59"},
        {"PROOFTEST_RETENTION_CLEANUP_INTERVAL_SECONDS": "86401"},
        {"PROOFTEST_RETENTION_CLEANUP_BATCH_SIZE": "not-an-integer"},
        {"PROOFTEST_RETENTION_CLEANUP_BATCH_SIZE": "0"},
        {"PROOFTEST_RETENTION_CLEANUP_BATCH_SIZE": "501"},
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
    assert settings.retention_cleanup_interval_seconds == DEFAULT_RETENTION_CLEANUP_INTERVAL_SECONDS
    assert settings.retention_cleanup_batch_size == DEFAULT_RETENTION_CLEANUP_BATCH_SIZE


@pytest.mark.parametrize(
    "interval",
    [MIN_RETENTION_CLEANUP_INTERVAL_SECONDS, 600, MAX_RETENTION_CLEANUP_INTERVAL_SECONDS],
)
def test_retention_cleanup_interval_accepts_safe_configured_values(interval: int) -> None:
    settings = _settings(PROOFTEST_RETENTION_CLEANUP_INTERVAL_SECONDS=str(interval))
    settings.require_auth_runtime()
    assert settings.retention_cleanup_interval_seconds == interval


def test_injected_invalid_retention_cleanup_interval_fails_runtime_validation() -> None:
    invalid_settings = replace(_settings(), retention_cleanup_interval_seconds=0)

    with pytest.raises(SettingsConfigurationError, match="RETENTION_CLEANUP_INTERVAL_SECONDS"):
        invalid_settings.require_auth_runtime()


@pytest.mark.parametrize("batch_size", [1, 100, MAX_RETENTION_CLEANUP_BATCH_SIZE])
def test_retention_cleanup_batch_size_accepts_safe_values(batch_size: int) -> None:
    settings = _settings(PROOFTEST_RETENTION_CLEANUP_BATCH_SIZE=str(batch_size))
    settings.require_auth_runtime()
    assert settings.retention_cleanup_batch_size == batch_size


def test_injected_invalid_retention_cleanup_batch_size_fails_runtime_validation() -> None:
    invalid_settings = replace(_settings(), retention_cleanup_batch_size=0)

    with pytest.raises(SettingsConfigurationError, match="RETENTION_CLEANUP_BATCH_SIZE"):
        invalid_settings.require_auth_runtime()


def test_valid_production_postgresql_and_https_origin_pass_runtime_validation() -> None:
    settings = _settings(
        PROOFTEST_ENVIRONMENT="production",
        PROOFTEST_FRONTEND_ORIGINS="https://app.example.test",
        DATABASE_URL=(
            "postgresql+psycopg://db.example.test/prooftest"
            "?sslmode=verify-full&sslrootcert=/etc/ssl/certs/rds-global-bundle.pem"
        ),
    )
    settings.require_auth_runtime()


def test_production_runtime_rejects_sqlite_database_url() -> None:
    settings = _settings(PROOFTEST_ENVIRONMENT="production")

    with pytest.raises(SettingsConfigurationError, match="DATABASE_URL"):
        settings.require_auth_runtime()


def test_production_runtime_rejects_postgresql_without_verified_rds_tls() -> None:
    settings = _settings(
        PROOFTEST_ENVIRONMENT="production",
        DATABASE_URL="postgresql+psycopg://db.example.test/prooftest",
    )

    with pytest.raises(SettingsConfigurationError, match="DATABASE_URL"):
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


def test_readiness_returns_safe_unavailable_response_when_database_check_fails(
    monkeypatch,
) -> None:
    settings = _settings()
    engine = create_engine(settings.database_url)

    def unavailable(_engine) -> None:
        raise DatabaseConnectionError("private database connection detail")

    monkeypatch.setattr(app_module, "check_database_connection", unavailable)
    app = create_app(settings=settings, database_engine_factory=lambda _settings: engine)

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {"status": "not_ready"}
    assert "private" not in response.text


def test_readiness_reports_ready_when_database_check_succeeds(monkeypatch) -> None:
    settings = _settings()
    engine = create_engine(settings.database_url)
    checked_engines = []
    monkeypatch.setattr(
        app_module,
        "check_database_connection",
        lambda checked: checked_engines.append(checked),
    )
    app = create_app(settings=settings, database_engine_factory=lambda _settings: engine)

    with TestClient(app) as client:
        response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready"}
    assert checked_engines == [engine]


def test_lifespan_starts_and_stops_retention_loop_before_engine_disposal(monkeypatch) -> None:
    settings = _settings()
    engine = create_engine(settings.database_url)
    started = threading.Event()
    stopped = threading.Event()
    app_holder = {}
    received_factories = []
    disposed = False
    original_dispose = engine.dispose

    async def wait_for_shutdown(
        factory, _interval_seconds, stop_event, _batch_size, profiles
    ) -> None:
        assert profiles is app_holder["app"].state.auth_runtime.profiles
        received_factories.append(factory)
        started.set()
        await stop_event.wait()
        stopped.set()

    monkeypatch.setattr("backend.api.app._retention_cleanup_loop", wait_for_shutdown)

    def tracked_dispose() -> None:
        nonlocal disposed
        assert stopped.is_set()
        assert app_holder["app"].state.retention_cleanup_task.done()
        disposed = True
        original_dispose()

    engine.dispose = tracked_dispose  # type: ignore[method-assign]
    app = create_app(
        settings=settings,
        database_engine_factory=lambda _settings: engine,
        provider_transport=TrackedTransport(),
    )
    app_holder["app"] = app

    with TestClient(app):
        assert started.wait(timeout=2)
        assert received_factories == [app.state.auth_runtime.session_factory]
        assert not app.state.retention_cleanup_task.done()

    assert stopped.is_set()
    assert disposed


def test_retention_cleanup_cycle_runs_all_operations(monkeypatch) -> None:
    calls = []

    class Repository:
        def __init__(self, _factory) -> None:
            pass

        def delete_expired_analyses(self, batch_size: int) -> int:
            calls.append(("analyses", batch_size))
            return 0

        def delete_expired_ai_usage_calls(self, batch_size: int) -> int:
            calls.append(("usage", batch_size))
            return 0

    class AuthRepository:
        def __init__(self, _factory) -> None:
            pass

        def delete_expired_sessions(self, batch_size: int) -> int:
            calls.append(("sessions", batch_size))
            return 0

        def delete_expired_oidc_transactions(self, batch_size: int) -> int:
            calls.append(("oidc", batch_size))
            return 0

    monkeypatch.setattr("backend.api.app.AnalysisRepository", Repository)
    monkeypatch.setattr("backend.api.app.AuthenticationRetentionRepository", AuthRepository)

    _run_retention_cleanup_cycle(object())  # type: ignore[arg-type]

    assert [name for name, _batch_size in calls] == ["analyses", "usage", "sessions", "oidc"]
    assert all(batch_size == 100 for _name, batch_size in calls)


def test_retention_cleanup_operations_fail_independently_and_log_safely(
    caplog, monkeypatch
) -> None:
    calls = []

    class Repository:
        def __init__(self, _factory) -> None:
            pass

        def delete_expired_analyses(self, _batch_size: int) -> int:
            calls.append("analyses")
            raise RuntimeError("private database detail")

        def delete_expired_ai_usage_calls(self, _batch_size: int) -> int:
            calls.append("usage")
            return 0

    class AuthRepository:
        def __init__(self, _factory) -> None:
            pass

        def delete_expired_sessions(self, _batch_size: int) -> int:
            calls.append("sessions")
            return 0

        def delete_expired_oidc_transactions(self, _batch_size: int) -> int:
            calls.append("oidc")
            return 0

    with caplog.at_level(logging.WARNING):
        monkeypatch.setattr("backend.api.app.AnalysisRepository", Repository)
        monkeypatch.setattr("backend.api.app.AuthenticationRetentionRepository", AuthRepository)
        _run_retention_cleanup_cycle(object())  # type: ignore[arg-type]

    assert calls == ["analyses", "usage", "sessions", "oidc"]
    assert "expired analyses" in caplog.text
    assert "private database detail" not in caplog.text


def test_retention_cleanup_batches_are_bounded() -> None:
    calls = []

    def always_full(batch_size: int) -> int:
        calls.append(batch_size)
        return batch_size

    _run_bounded_retention_operation(always_full, "expired analyses", 32)

    assert len(calls) == 5
    assert set(calls) == {32}


def test_retention_loop_cancellation_waits_for_inflight_cleanup(monkeypatch) -> None:
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def blocked_cycle(_factory, _batch_size) -> None:
        entered.set()
        release.wait(timeout=3)
        finished.set()

    monkeypatch.setattr("backend.api.app._run_retention_cleanup_cycle", blocked_cycle)

    async def exercise_cancellation() -> None:
        task = asyncio.create_task(
            _retention_cleanup_loop(object(), 0.01, asyncio.Event())  # type: ignore[arg-type]
        )
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        await asyncio.sleep(0.05)
        assert not task.done()
        task.cancel()
        await asyncio.sleep(0.05)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(exercise_cancellation())
    assert finished.is_set()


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
