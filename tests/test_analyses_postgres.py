"""PostgreSQL-only claim fencing tests; this module never creates or migrates schema."""

from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from threading import Barrier, Event
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete, event, func, insert, inspect, select, text, update
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from backend.analysis_engine import AnalysisResult, RuffStatus
from backend.analysis_engine import Finding as EngineFinding
from backend.api.analyses import _utc_timestamp
from backend.api.schemas import AIAssistanceResponse, AnalysisResponse
from backend.core.config import get_settings
from backend.persistence.analyses import (
    AnalysisClaimUnavailable,
    AnalysisQuotaExceeded,
    AnalysisRepository,
)
from backend.persistence.database import session_scope
from backend.persistence.models import (
    AIUsageCall,
    Analysis,
    Finding,
    OIDCLoginTransaction,
    Suggestion,
    User,
)
from backend.persistence.models import Session as AuthSession
from backend.persistence.retention import AuthenticationRetentionRepository

EXPECTED_TEST_HOST = "127.0.0.1"
EXPECTED_TEST_PORT = 5433
EXPECTED_TEST_DATABASE = "prooftest_test"
EXPECTED_TEST_USER = "postgres"
EXPECTED_ALEMBIC_REVISION = "20261221_0003"


def _target(url: URL) -> tuple[str, str | None, int | None, str | None]:
    return (url.drivername.split("+", maxsplit=1)[0], url.host, url.port, url.database)


def _validate_postgres_test_target(test_url: URL, application_url: URL | None) -> None:
    expected = (
        "postgresql",
        EXPECTED_TEST_HOST,
        EXPECTED_TEST_PORT,
        EXPECTED_TEST_DATABASE,
    )
    if _target(test_url) != expected or test_url.username != EXPECTED_TEST_USER:
        raise ValueError("PostgreSQL integration tests require the approved dedicated test target.")
    if application_url is not None and _target(test_url) == _target(application_url):
        raise ValueError("The PostgreSQL integration target matches the application database.")


def _verify_postgres_test_identity(
    connection,
    test_url: URL,
    application_url: URL | None,
) -> None:
    _validate_postgres_test_target(test_url, application_url)
    try:
        database, user, server_port = connection.execute(
            text("SELECT current_database(), current_user, inet_server_port()")
        ).one()
    except (SQLAlchemyError, TypeError, ValueError):
        raise RuntimeError(
            "The connected PostgreSQL test database identity could not be verified."
        ) from None

    if (
        database != test_url.database
        or user != test_url.username
        or server_port != test_url.port
        or database != EXPECTED_TEST_DATABASE
        or user != EXPECTED_TEST_USER
        or server_port != EXPECTED_TEST_PORT
    ):
        raise RuntimeError("The connected PostgreSQL identity is not the approved test database.")


@pytest.mark.parametrize(
    ("database", "user", "server_port"),
    [(EXPECTED_TEST_DATABASE, EXPECTED_TEST_USER, EXPECTED_TEST_PORT)],
)
def test_postgres_test_identity_accepts_only_matching_connected_target(
    database: str,
    user: str,
    server_port: int,
) -> None:
    test_url = make_url("postgresql+psycopg://postgres@127.0.0.1:5433/prooftest_test")

    class Result:
        def one(self) -> tuple[str, str, int]:
            return database, user, server_port

    class Connection:
        def execute(self, statement):
            assert str(statement) == ("SELECT current_database(), current_user, inet_server_port()")
            return Result()

    _verify_postgres_test_identity(Connection(), test_url, None)


@pytest.mark.parametrize(
    ("database", "user", "server_port"),
    [
        ("prooftest_db", EXPECTED_TEST_USER, EXPECTED_TEST_PORT),
        (EXPECTED_TEST_DATABASE, "application_user", EXPECTED_TEST_PORT),
        (EXPECTED_TEST_DATABASE, EXPECTED_TEST_USER, 5432),
    ],
)
def test_postgres_test_identity_rejects_connected_target_mismatch(
    database: str,
    user: str,
    server_port: int,
) -> None:
    test_url = make_url("postgresql+psycopg://postgres@127.0.0.1:5433/prooftest_test")

    class Result:
        def one(self) -> tuple[str, str, int]:
            return database, user, server_port

    class Connection:
        def execute(self, _statement):
            return Result()

    with pytest.raises(RuntimeError, match="not the approved test database"):
        _verify_postgres_test_identity(Connection(), test_url, None)


def test_postgres_test_identity_fails_closed_when_query_fails() -> None:
    test_url = make_url("postgresql+psycopg://postgres@127.0.0.1:5433/prooftest_test")

    class Connection:
        def execute(self, _statement):
            raise SQLAlchemyError("sensitive connection details")

    with pytest.raises(RuntimeError, match="identity could not be verified") as caught:
        _verify_postgres_test_identity(Connection(), test_url, None)
    assert "sensitive" not in str(caught.value)


@pytest.mark.parametrize(
    "target",
    [
        "postgresql+psycopg://postgres@127.0.0.1:5433/prooftest_db",
        "postgresql+psycopg://postgres@127.0.0.1:5432/prooftest_test",
        "postgresql+psycopg://postgres@localhost:5433/prooftest_test",
        "postgresql+psycopg://other@127.0.0.1:5433/prooftest_test",
    ],
)
def test_postgres_test_target_rejects_non_dedicated_configurations(target: str) -> None:
    with pytest.raises(ValueError, match="approved dedicated test target"):
        _validate_postgres_test_target(make_url(target), None)


def test_postgres_test_target_rejects_configured_application_database() -> None:
    test_url = make_url("postgresql+psycopg://postgres@127.0.0.1:5433/prooftest_test")

    with pytest.raises(ValueError, match="matches the application database"):
        _validate_postgres_test_target(test_url, test_url)


@pytest.fixture(scope="module")
def postgres_analysis_factory():
    raw_url = os.getenv("PROOFTEST_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("PROOFTEST_TEST_DATABASE_URL is not configured")
    try:
        test_url = make_url(raw_url)
        configured_url = get_settings().database_url
        application_url = make_url(configured_url) if configured_url else None
    except (SQLAlchemyError, TypeError, ValueError):
        pytest.fail("PostgreSQL test database configuration is invalid; URL values are hidden.")
    try:
        _validate_postgres_test_target(test_url, application_url)
    except ValueError as error:
        pytest.fail(str(error))

    engine = create_engine(
        test_url,
        pool_pre_ping=True,
        pool_size=3,
        max_overflow=0,
        hide_parameters=True,
    )
    try:
        with engine.connect() as connection:
            _verify_postgres_test_identity(connection, test_url, application_url)
            inspector = inspect(connection)
            if not all(
                inspector.has_table(name)
                for name in (
                    "users",
                    "sessions",
                    "oidc_login_transactions",
                    "analyses",
                    "findings",
                    "suggestions",
                    "ai_usage_calls",
                )
            ):
                pytest.skip("Required analysis tables are absent; migrations are not run here.")
            index_names = {index["name"] for index in inspector.get_indexes("analyses")}
            if "uq_analyses_one_processing_per_owner" not in index_names:
                pytest.skip(
                    "The per-owner processing index is absent; migrations are not run here."
                )
            session_index_names = {index["name"] for index in inspector.get_indexes("sessions")}
            if not {"ix_sessions_expires_at", "ix_sessions_revoked_at"} <= session_index_names:
                pytest.skip(
                    "Authentication retention indexes are absent; migrations are not run here."
                )
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one_or_none()
            if revision != EXPECTED_ALEMBIC_REVISION:
                pytest.skip("The expected Alembic revision is absent; migrations are not run here.")
            isolation = connection.execute(text("SHOW transaction_isolation")).scalar_one()
            if isolation.lower() != "read committed":
                pytest.skip("PostgreSQL analysis concurrency tests require READ COMMITTED.")
        yield engine, sessionmaker(bind=engine, expire_on_commit=False)
    except SQLAlchemyError:
        pytest.fail("Dedicated PostgreSQL analysis test database is unavailable; details hidden.")
    finally:
        engine.dispose()


@pytest.fixture
def postgres_analysis_context(postgres_analysis_factory):
    engine, factory = postgres_analysis_factory
    user_id = uuid4()
    with session_scope(factory) as db:
        db.add(
            User(
                id=user_id,
                oidc_issuer="https://analysis-test.invalid",
                oidc_subject=str(user_id),
            )
        )
    yield engine, factory, user_id
    with engine.begin() as connection:
        connection.execute(delete(User).where(User.id == user_id))


def _result() -> AnalysisResult:
    finding = EngineFinding(
        "AST100",
        "Function has no docstring",
        "Add a short docstring.",
        "info",
        1,
        1,
        "sample.py:1:1",
        "python_ast",
    )
    return AnalysisResult("sample.py", (finding,), RuffStatus.COMPLETED)


def test_postgres_aware_local_timestamp_builds_utc_analysis_response(
    postgres_analysis_factory,
) -> None:
    engine, _factory = postgres_analysis_factory
    with engine.connect() as connection:
        with connection.begin():
            connection.execute(text("SET LOCAL TIME ZONE 'Asia/Kolkata'"))
            postgres_timestamp = connection.execute(
                text("SELECT TIMESTAMPTZ '2026-01-02 03:04:05+00:00'")
            ).scalar_one()

    assert postgres_timestamp.utcoffset() == timedelta(hours=5, minutes=30)
    response = AnalysisResponse(
        request_id="req_postgres_timestamp_test",
        analysis_id="an_postgres_timestamp_test",
        status="completed",
        created_at=_utc_timestamp(postgres_timestamp),
        completed_at=_utc_timestamp(postgres_timestamp),
        filename="main.py",
        ruff_status="completed",
        ruff_message=None,
        findings_truncated=False,
        findings=[],
        suggestions=[],
        ai_assistance=AIAssistanceResponse(status="not_requested", code=None),
    )

    assert response.created_at.utcoffset() == timedelta(0)
    assert response.completed_at.utcoffset() == timedelta(0)


def test_postgres_reclaimed_claim_rejects_old_worker(postgres_analysis_context) -> None:
    engine, factory, user_id = postgres_analysis_context
    repository = AnalysisRepository(factory)
    old_claim = repository.create_claim(user_id, False, time.monotonic() + 20)
    with factory.begin() as db:
        db.execute(
            update(Analysis)
            .where(Analysis.id == old_claim.id)
            .values(lease_expires_at=func.clock_timestamp() - text("INTERVAL '1 second'"))
        )
    new_claim = repository.create_claim(user_id, False, time.monotonic() + 20)

    with pytest.raises(AnalysisClaimUnavailable):
        repository.complete_claim(
            analysis_id=old_claim.id,
            owner_user_id=user_id,
            source_name="sample.py",
            result=_result(),
            response_builder=lambda _analysis, _findings: "unused",
        )

    with factory() as db:
        assert db.get(Analysis, old_claim.id) is None
        assert db.get(Analysis, new_claim.id).status == "processing"
        assert db.scalar(select(Finding.id)) is None
    repository.remove_claim(new_claim.id, user_id)


def test_postgres_completion_lock_wins_against_expired_claim_reclamation(
    postgres_analysis_context,
) -> None:
    engine, factory, user_id = postgres_analysis_context
    repository = AnalysisRepository(factory)
    claim = repository.create_claim(user_id, False, time.monotonic() + 20)
    with factory.begin() as db:
        db.execute(
            update(Analysis)
            .where(Analysis.id == claim.id)
            .values(lease_expires_at=func.clock_timestamp() + text("INTERVAL '2 seconds'"))
        )
    with factory() as db:
        expires_at = db.scalar(select(Analysis.lease_expires_at).where(Analysis.id == claim.id))

    completion_updated = Event()
    allow_completion_commit = Event()
    delete_started = Event()

    def on_delete(_connection, _cursor, statement, _parameters, _context, _executemany) -> None:
        if statement.lstrip().upper().startswith("DELETE FROM ANALYSES"):
            delete_started.set()

    def complete() -> str:
        def hold_after_update(_analysis, _findings):
            completion_updated.set()
            if not allow_completion_commit.wait(timeout=10):
                raise TimeoutError("test synchronization timed out")
            return "completed"

        return repository.complete_claim(
            analysis_id=claim.id,
            owner_user_id=user_id,
            source_name="sample.py",
            result=_result(),
            response_builder=hold_after_update,
        )

    event.listen(engine, "before_cursor_execute", on_delete)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            completion = pool.submit(complete)
            assert completion_updated.wait(timeout=5)

            def reclaim() -> Analysis:
                with engine.connect() as connection:
                    while connection.scalar(select(func.clock_timestamp())) < expires_at:
                        time.sleep(0.01)
                return repository.create_claim(user_id, False, time.monotonic() + 20)

            replacement = pool.submit(reclaim)
            try:
                assert delete_started.wait(timeout=5)
                with pytest.raises(FutureTimeoutError):
                    replacement.result(timeout=0.1)
            finally:
                allow_completion_commit.set()

            assert completion.result(timeout=5) == "completed"
            new_claim = replacement.result(timeout=5)
    finally:
        event.remove(engine, "before_cursor_execute", on_delete)

    with factory() as db:
        completed = db.get(Analysis, claim.id)
        assert completed.status == "completed"
        assert db.get(Analysis, new_claim.id).status == "processing"
        assert len(db.scalars(select(Finding).where(Finding.analysis_id == claim.id)).all()) == 1
    repository.remove_claim(new_claim.id, user_id)


def test_postgres_history_owner_scope_and_delete_cascades(postgres_analysis_context) -> None:
    _engine, factory, user_id = postgres_analysis_context
    repository = AnalysisRepository(factory)
    claim = repository.create_claim(user_id, False, time.monotonic() + 20)
    usage_id = uuid4()
    control_usage_id = uuid4()

    try:
        repository.complete_claim(
            analysis_id=claim.id,
            owner_user_id=user_id,
            source_name="sample.py",
            result=_result(),
            response_builder=lambda _analysis, _findings: None,
        )
        with session_scope(factory) as db:
            db.add(
                Suggestion(
                    analysis_id=claim.id,
                    ordinal=0,
                    text="Use a descriptive name.",
                    advisory=True,
                    model_identifier="test-model",
                )
            )
            db.add_all(
                [
                    AIUsageCall(
                        id=usage_id,
                        analysis_id=claim.id,
                        day_utc=date.today(),
                        state="reserved",
                        reserved_cost_usd=Decimal("0"),
                        model_identifier="test-model",
                        retention_expires_at=datetime.now(UTC) + timedelta(days=62),
                    ),
                    AIUsageCall(
                        id=control_usage_id,
                        analysis_id=None,
                        day_utc=date.today(),
                        state="reserved",
                        reserved_cost_usd=Decimal("0"),
                        model_identifier="test-model",
                        retention_expires_at=datetime.now(UTC) + timedelta(days=62),
                    ),
                ]
            )

        with factory() as db:
            linked_usage = db.get(AIUsageCall, usage_id)
            control_usage = db.get(AIUsageCall, control_usage_id)
            assert linked_usage is not None
            assert linked_usage.analysis_id == claim.id
            assert control_usage is not None
            assert control_usage.analysis_id is None

        records, cursor = repository.list_completed(user_id, 1)
        assert cursor is None
        assert len(records) == 1
        assert records[0].analysis.id == claim.id
        assert records[0].finding_count == 1
        assert records[0].suggestion_count == 1
        assert repository.get_completed(claim.id, uuid4()) is None
        assert repository.delete_completed(claim.id, uuid4()) is False

        assert repository.delete_completed(claim.id, user_id) is True
        assert repository.delete_completed(claim.id, user_id) is False
        with factory() as db:
            assert db.get(Analysis, claim.id) is None
            assert db.scalar(select(Finding.id).where(Finding.analysis_id == claim.id)) is None
            assert (
                db.scalar(select(Suggestion.id).where(Suggestion.analysis_id == claim.id)) is None
            )

            linked_usage = db.get(AIUsageCall, usage_id)
            control_usage = db.get(AIUsageCall, control_usage_id)
            assert linked_usage is not None
            assert linked_usage.analysis_id is None
            assert control_usage is not None
            assert control_usage.analysis_id is None
    finally:
        with _engine.begin() as connection:
            connection.execute(
                delete(AIUsageCall).where(AIUsageCall.id.in_((usage_id, control_usage_id)))
            )


def _terminal_analysis(
    owner_user_id,
    status: str,
    retention_expires_at,
    *,
    analysis_id=None,
) -> Analysis:
    now = datetime.now(UTC)
    return Analysis(
        id=analysis_id or uuid4(),
        owner_user_id=owner_user_id,
        status=status,
        source_kind="text",
        source_name="retention-test.py" if status == "completed" else None,
        include_ai_explanation=False,
        created_at=now,
        lease_expires_at=None,
        finished_at=now,
        retention_expires_at=retention_expires_at,
        error_code="retention_test_failure" if status == "failed" else None,
        ai_status="not_requested",
    )


def test_postgres_retention_cleanup_uses_inclusive_database_time_boundary(
    postgres_analysis_context,
) -> None:
    engine, _factory, owner_id = postgres_analysis_context
    analysis_id = uuid4()

    with engine.connect() as connection, connection.begin():
        connection.execute(
            insert(Analysis).values(
                id=analysis_id,
                owner_user_id=owner_id,
                status="completed",
                source_kind="text",
                source_name="retention-boundary.py",
                include_ai_explanation=False,
                finished_at=func.current_timestamp(),
                retention_expires_at=func.current_timestamp(),
                ai_status="not_requested",
            )
        )
        bound_factory = sessionmaker(
            bind=connection,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        )
        repository = AnalysisRepository(bound_factory)

        assert repository.delete_expired_analyses() == 1
        assert connection.scalar(select(Analysis.id).where(Analysis.id == analysis_id)) is None


def test_postgres_retention_cleanup_is_bounded_idempotent_and_preserves_ledger_deadlines(
    postgres_analysis_context,
) -> None:
    engine, factory, owner_id = postgres_analysis_context
    other_owner_id = uuid4()
    expired_completed_id = uuid4()
    expired_failed_id = uuid4()
    unexpired_other_owner_id = uuid4()
    retained_usage_id = uuid4()
    expired_usage_id = uuid4()
    repository = AnalysisRepository(factory)

    with factory() as db:
        database_now = db.scalar(select(func.current_timestamp()))
    assert database_now is not None
    expired_at = database_now - timedelta(seconds=1)
    future_expiry = database_now + timedelta(days=1)

    try:
        with session_scope(factory) as db:
            db.add(
                User(
                    id=other_owner_id,
                    oidc_issuer="https://retention-test.invalid",
                    oidc_subject=str(other_owner_id),
                )
            )
            db.add_all(
                [
                    _terminal_analysis(
                        owner_id,
                        "completed",
                        expired_at,
                        analysis_id=expired_completed_id,
                    ),
                    _terminal_analysis(
                        other_owner_id,
                        "failed",
                        expired_at,
                        analysis_id=expired_failed_id,
                    ),
                    _terminal_analysis(
                        other_owner_id,
                        "completed",
                        future_expiry,
                        analysis_id=unexpired_other_owner_id,
                    ),
                ]
            )
            db.add_all(
                [
                    Finding(
                        analysis_id=expired_completed_id,
                        ordinal=0,
                        category="static_analysis",
                        rule_id="AST100",
                        origin="python_ast",
                        severity="info",
                        title="Retention test finding",
                        description="Must cascade with the expired parent.",
                        line_number=1,
                        column_number=1,
                    ),
                    Suggestion(
                        analysis_id=expired_completed_id,
                        ordinal=0,
                        text="Retention test suggestion.",
                        advisory=True,
                        model_identifier="retention-test-model",
                    ),
                    AIUsageCall(
                        id=retained_usage_id,
                        analysis_id=expired_completed_id,
                        day_utc=date.today(),
                        state="reserved",
                        reserved_cost_usd=Decimal("0"),
                        model_identifier="retention-test-model",
                        retention_expires_at=future_expiry,
                    ),
                    AIUsageCall(
                        id=expired_usage_id,
                        analysis_id=unexpired_other_owner_id,
                        day_utc=date.today(),
                        state="reserved",
                        reserved_cost_usd=Decimal("0"),
                        model_identifier="retention-test-model",
                        retention_expires_at=expired_at,
                    ),
                ]
            )

        assert repository.delete_expired_analyses(batch_size=1) == 1
        assert repository.delete_expired_analyses(batch_size=1) == 1
        assert repository.delete_expired_analyses(batch_size=1) == 0

        with factory() as db:
            assert db.get(Analysis, expired_completed_id) is None
            assert db.get(Analysis, expired_failed_id) is None
            assert db.get(Analysis, unexpired_other_owner_id) is not None
            assert (
                db.scalar(select(Finding.id).where(Finding.analysis_id == expired_completed_id))
                is None
            )
            assert (
                db.scalar(
                    select(Suggestion.id).where(Suggestion.analysis_id == expired_completed_id)
                )
                is None
            )
            retained_usage = db.get(AIUsageCall, retained_usage_id)
            assert retained_usage is not None
            assert retained_usage.analysis_id is None
            assert db.get(AIUsageCall, expired_usage_id) is not None

        assert repository.delete_expired_ai_usage_calls(batch_size=1) == 1
        assert repository.delete_expired_ai_usage_calls(batch_size=1) == 0
        with factory() as db:
            assert db.get(AIUsageCall, expired_usage_id) is None
            assert db.get(AIUsageCall, retained_usage_id) is not None
    finally:
        with engine.begin() as connection:
            connection.execute(
                delete(AIUsageCall).where(AIUsageCall.id.in_((retained_usage_id, expired_usage_id)))
            )
            connection.execute(delete(User).where(User.id == other_owner_id))


def test_postgres_auth_retention_cleanup_boundaries_and_batch_limits(
    postgres_analysis_context,
) -> None:
    _engine, factory, owner_id = postgres_analysis_context
    other_owner_id = uuid4()
    session_ids = [uuid4() for _ in range(4)]
    transaction_ids = [uuid4() for _ in range(4)]
    repository = AuthenticationRetentionRepository(factory)

    with factory() as db:
        database_now = db.scalar(select(func.current_timestamp()))
    assert database_now is not None
    old_time = database_now - timedelta(minutes=1)
    future_time = database_now + timedelta(hours=1)

    try:
        with session_scope(factory) as db:
            db.add(
                User(
                    id=other_owner_id,
                    oidc_issuer="https://auth-retention-test.invalid",
                    oidc_subject=str(other_owner_id),
                )
            )
            db.add_all(
                [
                    AuthSession(
                        id=session_ids[0],
                        user_id=owner_id,
                        token_hash=b"a" * 32,
                        csrf_token_hash=b"b" * 32,
                        created_at=old_time - timedelta(seconds=1),
                        expires_at=old_time,
                    ),
                    AuthSession(
                        id=session_ids[1],
                        user_id=owner_id,
                        token_hash=b"c" * 32,
                        csrf_token_hash=b"d" * 32,
                        created_at=old_time,
                        expires_at=future_time,
                        revoked_at=old_time,
                    ),
                    AuthSession(
                        id=session_ids[2],
                        user_id=owner_id,
                        token_hash=b"e" * 32,
                        csrf_token_hash=b"f" * 32,
                        created_at=old_time,
                        expires_at=future_time,
                    ),
                    AuthSession(
                        id=session_ids[3],
                        user_id=other_owner_id,
                        token_hash=b"g" * 32,
                        csrf_token_hash=b"h" * 32,
                        created_at=old_time - timedelta(seconds=1),
                        expires_at=old_time,
                    ),
                ]
            )
            db.add_all(
                [
                    OIDCLoginTransaction(
                        id=transaction_ids[0],
                        state_hash=b"i" * 32,
                        nonce_hash=b"j" * 32,
                        browser_binding_hash=b"k" * 32,
                        pkce_verifier_ciphertext=b"ciphertext",
                        created_at=old_time - timedelta(seconds=1),
                        expires_at=old_time,
                    ),
                    OIDCLoginTransaction(
                        id=transaction_ids[1],
                        state_hash=b"l" * 32,
                        nonce_hash=b"m" * 32,
                        browser_binding_hash=b"n" * 32,
                        pkce_verifier_ciphertext=b"ciphertext",
                        created_at=old_time,
                        expires_at=future_time,
                        consumed_at=old_time,
                    ),
                    OIDCLoginTransaction(
                        id=transaction_ids[2],
                        state_hash=b"o" * 32,
                        nonce_hash=b"p" * 32,
                        browser_binding_hash=b"q" * 32,
                        pkce_verifier_ciphertext=b"ciphertext",
                        created_at=old_time,
                        expires_at=future_time,
                    ),
                    OIDCLoginTransaction(
                        id=transaction_ids[3],
                        state_hash=b"r" * 32,
                        nonce_hash=b"s" * 32,
                        browser_binding_hash=b"t" * 32,
                        pkce_verifier_ciphertext=b"ciphertext",
                        created_at=old_time - timedelta(seconds=1),
                        expires_at=old_time,
                    ),
                ]
            )

        assert repository.delete_expired_sessions(batch_size=1) == 1
        assert repository.delete_expired_sessions(batch_size=1) == 1
        assert repository.delete_expired_sessions(batch_size=1) == 1
        assert repository.delete_expired_sessions(batch_size=1) == 0
        assert repository.delete_expired_oidc_transactions(batch_size=1) == 1
        assert repository.delete_expired_oidc_transactions(batch_size=1) == 1
        assert repository.delete_expired_oidc_transactions(batch_size=1) == 1
        assert repository.delete_expired_oidc_transactions(batch_size=1) == 0

        with factory() as db:
            assert db.get(AuthSession, session_ids[0]) is None
            assert db.get(AuthSession, session_ids[1]) is None
            assert db.get(AuthSession, session_ids[2]) is not None
            assert db.get(AuthSession, session_ids[3]) is None
            assert db.get(OIDCLoginTransaction, transaction_ids[0]) is None
            assert db.get(OIDCLoginTransaction, transaction_ids[1]) is None
            assert db.get(OIDCLoginTransaction, transaction_ids[2]) is not None
            assert db.get(OIDCLoginTransaction, transaction_ids[3]) is None
    finally:
        with _engine.begin() as connection:
            connection.execute(delete(AuthSession).where(AuthSession.id.in_(session_ids)))
            connection.execute(
                delete(OIDCLoginTransaction).where(OIDCLoginTransaction.id.in_(transaction_ids))
            )
            connection.execute(delete(User).where(User.id == other_owner_id))


def test_postgres_auth_retention_cleanup_uses_inclusive_expiry_boundary(
    postgres_analysis_context,
) -> None:
    engine, factory, owner_id = postgres_analysis_context
    session_id = uuid4()
    transaction_id = uuid4()
    with engine.connect() as connection, connection.begin():
        connection.execute(
            insert(AuthSession).values(
                id=session_id,
                user_id=owner_id,
                token_hash=b"u" * 32,
                csrf_token_hash=b"v" * 32,
                created_at=func.current_timestamp() - text("INTERVAL '1 second'"),
                expires_at=func.current_timestamp(),
            )
        )
        connection.execute(
            insert(OIDCLoginTransaction).values(
                id=transaction_id,
                state_hash=b"w" * 32,
                nonce_hash=b"x" * 32,
                browser_binding_hash=b"y" * 32,
                pkce_verifier_ciphertext=b"ciphertext",
                created_at=func.current_timestamp() - text("INTERVAL '1 second'"),
                expires_at=func.current_timestamp(),
            )
        )
        bound_factory = sessionmaker(
            bind=connection,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        )
        bound_repository = AuthenticationRetentionRepository(bound_factory)
        assert bound_repository.delete_expired_sessions() == 1
        assert bound_repository.delete_expired_oidc_transactions() == 1


def test_postgres_auth_retention_cleanup_skips_locked_rows(postgres_analysis_context) -> None:
    engine, factory, owner_id = postgres_analysis_context
    session_ids = [uuid4(), uuid4()]
    transaction_ids = [uuid4(), uuid4()]
    repository = AuthenticationRetentionRepository(factory)
    expired_at = datetime.now(UTC) - timedelta(minutes=1)

    try:
        with session_scope(factory) as db:
            db.add_all(
                [
                    AuthSession(
                        id=session_id,
                        user_id=owner_id,
                        token_hash=bytes([index + 1]) * 32,
                        csrf_token_hash=bytes([index + 11]) * 32,
                        created_at=expired_at - timedelta(minutes=1),
                        expires_at=expired_at,
                    )
                    for index, session_id in enumerate(session_ids)
                ]
            )
            db.add_all(
                [
                    OIDCLoginTransaction(
                        id=transaction_id,
                        state_hash=bytes([index + 21]) * 32,
                        nonce_hash=bytes([index + 31]) * 32,
                        browser_binding_hash=bytes([index + 41]) * 32,
                        pkce_verifier_ciphertext=b"ciphertext",
                        created_at=expired_at - timedelta(minutes=1),
                        expires_at=expired_at,
                    )
                    for index, transaction_id in enumerate(transaction_ids)
                ]
            )

        with engine.connect() as connection, connection.begin():
            connection.execute(
                select(AuthSession.id).where(AuthSession.id == session_ids[0]).with_for_update()
            ).one()
            connection.execute(
                select(OIDCLoginTransaction.id)
                .where(OIDCLoginTransaction.id == transaction_ids[0])
                .with_for_update()
            ).one()
            assert repository.delete_expired_sessions(batch_size=1) == 1
            assert repository.delete_expired_oidc_transactions(batch_size=1) == 1

        with factory() as db:
            assert db.get(AuthSession, session_ids[0]) is not None
            assert db.get(AuthSession, session_ids[1]) is None
            assert db.get(OIDCLoginTransaction, transaction_ids[0]) is not None
            assert db.get(OIDCLoginTransaction, transaction_ids[1]) is None
    finally:
        with engine.begin() as connection:
            connection.execute(delete(AuthSession).where(AuthSession.id.in_(session_ids)))
            connection.execute(
                delete(OIDCLoginTransaction).where(OIDCLoginTransaction.id.in_(transaction_ids))
            )


def test_postgres_concurrent_admission_cannot_bypass_rolling_quota(
    postgres_analysis_context,
) -> None:
    _engine, factory, user_id = postgres_analysis_context
    repository = AnalysisRepository(factory)
    for _ in range(4):
        attempt = repository.admit_attempt(user_id, time.monotonic() + 20)
        assert repository.finalize_failed_attempt(attempt.analysis_id, user_id, "invalid_input")

    start = Barrier(2)

    def admit():
        start.wait(timeout=5)
        try:
            return repository.admit_attempt(user_id, time.monotonic() + 20)
        except AnalysisQuotaExceeded:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _index: admit(), range(2)))

    accepted = [outcome for outcome in outcomes if outcome is not None]
    rejected = [outcome for outcome in outcomes if outcome is None]
    assert len(accepted) == 1
    assert len(rejected) == 1
    assert not accepted[0].active_conflict
    assert repository.finalize_failed_attempt(accepted[0].analysis_id, user_id, "invalid_input")
    with factory() as db:
        assert (
            db.scalar(select(func.count(Analysis.id)).where(Analysis.owner_user_id == user_id)) == 5
        )
