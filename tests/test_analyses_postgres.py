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
from sqlalchemy import create_engine, delete, event, func, inspect, select, text, update
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from backend.analysis_engine import AnalysisResult, RuffStatus
from backend.analysis_engine import Finding as EngineFinding
from backend.core.config import get_settings
from backend.persistence.analyses import (
    AnalysisClaimUnavailable,
    AnalysisQuotaExceeded,
    AnalysisRepository,
)
from backend.persistence.database import session_scope
from backend.persistence.models import AIUsageCall, Analysis, Finding, Suggestion, User


def _target(url: URL) -> tuple[str, str | None, int | None, str | None]:
    return (url.drivername.split("+", maxsplit=1)[0], url.host, url.port, url.database)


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
    if test_url.drivername.split("+", maxsplit=1)[0] != "postgresql":
        pytest.fail("PROOFTEST_TEST_DATABASE_URL must target PostgreSQL; URL values are hidden.")
    if (test_url.database or "").casefold() == "prooftest_db":
        pytest.fail("The application database is prohibited for integration tests.")
    if application_url is not None and _target(test_url) == _target(application_url):
        pytest.fail("The integration database matches DATABASE_URL and is prohibited.")

    engine = create_engine(
        test_url,
        pool_pre_ping=True,
        pool_size=3,
        max_overflow=0,
        hide_parameters=True,
    )
    try:
        with engine.connect() as connection:
            inspector = inspect(connection)
            if not all(
                inspector.has_table(name)
                for name in ("users", "analyses", "findings", "suggestions", "ai_usage_calls")
            ):
                pytest.skip("Required analysis tables are absent; migrations are not run here.")
            index_names = {index["name"] for index in inspector.get_indexes("analyses")}
            if "uq_analyses_one_processing_per_owner" not in index_names:
                pytest.skip(
                    "The per-owner processing index is absent; migrations are not run here."
                )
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
        db.add(
            AIUsageCall(
                analysis_id=claim.id,
                day_utc=date.today(),
                state="reserved",
                reserved_cost_usd=Decimal("0"),
                model_identifier="test-model",
                retention_expires_at=datetime.now(UTC) + timedelta(days=62),
            )
        )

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
        assert db.scalar(select(Suggestion.id).where(Suggestion.analysis_id == claim.id)) is None
        usage = db.scalar(select(AIUsageCall).where(AIUsageCall.analysis_id.is_(None)))
        assert usage is not None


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
