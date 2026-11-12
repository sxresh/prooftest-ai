"""Opt-in concurrency test requiring a dedicated PostgreSQL test database.

Set PROOFTEST_TEST_DATABASE_URL to a pre-migrated disposable database. This module
never falls back to DATABASE_URL and never creates schema or runs migrations.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, delete, event, inspect, select, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from backend.core.config import get_settings
from backend.persistence.models import OIDCLoginTransaction
from backend.security.oidc_transactions import OIDCTransactionService
from backend.security.tokens import PKCEVerifierCipher


def _target(url: URL) -> tuple[str, str | None, int | None, str | None]:
    return (url.drivername.split("+", maxsplit=1)[0], url.host, url.port, url.database)


def _schema_problem(connection: object) -> str | None:
    inspector = inspect(connection)
    table_name = "oidc_login_transactions"
    if not inspector.has_table(table_name):
        return "Required OIDC transaction schema is absent; migrations are not run here."

    columns = {column["name"] for column in inspector.get_columns(table_name)}
    required_columns = {
        "id",
        "state_hash",
        "nonce_hash",
        "browser_binding_hash",
        "pkce_verifier_ciphertext",
        "created_at",
        "expires_at",
        "consumed_at",
    }
    if not required_columns.issubset(columns):
        return "Required OIDC transaction columns are absent; migrations are not run here."

    unique_names = {item["name"] for item in inspector.get_unique_constraints(table_name)}
    check_names = {item["name"] for item in inspector.get_check_constraints(table_name)}
    index_names = {item["name"] for item in inspector.get_indexes(table_name)}
    if "uq_oidc_login_transactions_state_hash" not in unique_names:
        return "Required OIDC state uniqueness constraint is absent."
    if "ck_oidc_login_transactions_hash_lengths" not in check_names:
        return "Required OIDC hash-length constraint is absent."
    if "ix_oidc_login_transactions_expiry" not in index_names:
        return "Required OIDC expiry index is absent."
    return None


@pytest.fixture(scope="module")
def postgres_transaction_context():
    raw_test_url = os.getenv("PROOFTEST_TEST_DATABASE_URL")
    if not raw_test_url:
        pytest.skip("PROOFTEST_TEST_DATABASE_URL is not configured")

    try:
        test_url = make_url(raw_test_url)
        application_url_text = get_settings().database_url
        application_url = make_url(application_url_text) if application_url_text else None
    except (SQLAlchemyError, TypeError, ValueError):
        pytest.fail("PostgreSQL test database configuration is invalid; URL values are hidden.")

    if test_url.drivername.split("+", maxsplit=1)[0] != "postgresql":
        pytest.fail("PROOFTEST_TEST_DATABASE_URL must target PostgreSQL; URL values are hidden.")
    if (test_url.database or "").casefold() == "prooftest_db":
        pytest.fail("The application database is prohibited for integration tests.")
    if application_url is not None and _target(test_url) == _target(application_url):
        pytest.fail("The integration database matches DATABASE_URL and is prohibited.")

    try:
        engine = create_engine(
            test_url,
            pool_pre_ping=True,
            pool_size=3,
            max_overflow=0,
            hide_parameters=True,
        )
    except (SQLAlchemyError, ValueError):
        pytest.fail(
            "Dedicated PostgreSQL test database configuration is invalid; URL values are hidden."
        )

    try:
        with engine.connect() as connection:
            schema_problem = _schema_problem(connection)
            isolation = connection.execute(text("SHOW transaction_isolation")).scalar_one()
    except SQLAlchemyError:
        engine.dispose()
        pytest.fail(
            "Dedicated PostgreSQL test database is unavailable; connection details are hidden."
        )
    if schema_problem:
        engine.dispose()
        pytest.fail(schema_problem)
    if isolation.lower() != "read committed":
        engine.dispose()
        pytest.fail("OIDC concurrency test requires PostgreSQL READ COMMITTED isolation.")

    factory = sessionmaker(bind=engine, expire_on_commit=False)
    cipher = PKCEVerifierCipher([Fernet.generate_key()])
    try:
        yield engine, factory, cipher
    finally:
        engine.dispose()


def test_postgres_concurrent_consumption_is_single_use(postgres_transaction_context):
    engine, factory, cipher = postgres_transaction_context
    service = OIDCTransactionService(factory, cipher)
    credentials = service.create_transaction()
    update_barrier = Barrier(2)

    def before_cursor_execute(
        _connection: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        if statement.lstrip().upper().startswith("UPDATE OIDC_LOGIN_TRANSACTIONS"):
            update_barrier.wait(timeout=15)

    event.listen(engine, "before_cursor_execute", before_cursor_execute)

    def consume() -> object:
        # Each worker invokes the service independently, creating its own Session and
        # checked-out PostgreSQL connection while its SELECT has completed.
        return OIDCTransactionService(factory, cipher).consume_transaction(
            credentials.state, credentials.browser_binding_value
        )

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _index: consume(), range(2)))
    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)
        # Delete only this test's row. No schema or unrelated records are touched.
        with engine.begin() as connection:
            connection.execute(
                delete(OIDCLoginTransaction).where(
                    OIDCLoginTransaction.id == credentials.transaction_id
                )
            )

    successes = [result for result in results if result is not None]
    assert len(successes) == 1
    assert len(results) - len(successes) == 1
    assert successes[0].transaction_id == credentials.transaction_id


def test_postgres_transaction_row_is_consumed(postgres_transaction_context):
    engine, factory, cipher = postgres_transaction_context
    service = OIDCTransactionService(factory, cipher)
    credentials = service.create_transaction()
    transaction_id: UUID = credentials.transaction_id
    try:
        assert (
            service.consume_transaction(credentials.state, credentials.browser_binding_value)
            is not None
        )
        with factory() as db:
            consumed_at = db.scalar(
                select(OIDCLoginTransaction.consumed_at).where(
                    OIDCLoginTransaction.id == transaction_id
                )
            )
        assert consumed_at is not None and consumed_at.tzinfo is not None
    finally:
        with engine.begin() as connection:
            connection.execute(
                delete(OIDCLoginTransaction).where(OIDCLoginTransaction.id == transaction_id)
            )
