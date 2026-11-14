"""PostgreSQL engine creation and a non-destructive connection check."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session as ORMSession
from sqlalchemy.orm import sessionmaker

from backend.core.config import Settings, get_settings


class DatabaseConfigurationError(RuntimeError):
    """Raised when the database connection is not configured safely."""


class DatabaseConnectionError(RuntimeError):
    """Raised when the database cannot complete a health query."""


def create_database_engine(settings: Settings | None = None) -> Engine:
    """Create a SQLAlchemy engine without connecting or creating tables."""
    database_url = (settings or get_settings()).database_url
    if not database_url:
        raise DatabaseConfigurationError("DATABASE_URL is required for PostgreSQL access.")

    try:
        return create_engine(
            database_url,
            pool_pre_ping=True,
            hide_parameters=True,
        )
    except (SQLAlchemyError, ValueError):
        # Do not include the URL or a driver exception that might contain credentials.
        raise DatabaseConfigurationError("DATABASE_URL is invalid or unsupported.") from None


def check_database_connection(engine: Engine) -> None:
    """Run a read-only SELECT 1 to verify connectivity; no schema is created."""
    try:
        with engine.connect() as connection:
            result = connection.execute(text("SELECT 1")).scalar_one()
    except SQLAlchemyError:
        raise DatabaseConnectionError("PostgreSQL connection check failed.") from None

    if result != 1:
        raise DatabaseConnectionError("PostgreSQL connection check returned an unexpected result.")


def create_session_factory(engine: Engine) -> sessionmaker[ORMSession]:
    """Create a session factory without opening a database connection."""
    return sessionmaker(bind=engine, expire_on_commit=False)


@contextmanager
def session_scope(
    factory: sessionmaker[ORMSession],
    *,
    before_commit: Callable[[], None] | None = None,
    after_commit: Callable[[], None] | None = None,
) -> Iterator[ORMSession]:
    """Commit on success and always roll back failures and close the session."""
    session = factory()
    try:
        yield session
        if before_commit is not None:
            before_commit()
        try:
            session.commit()
        finally:
            if after_commit is not None and before_commit is not None:
                after_commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()
