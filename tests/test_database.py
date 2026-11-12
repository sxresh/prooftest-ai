"""Tests for safe database configuration and non-destructive connectivity."""

import pytest
from sqlalchemy import create_engine

from backend.core.config import Settings
from backend.persistence.database import (
    DatabaseConfigurationError,
    check_database_connection,
    create_database_engine,
)


def test_database_engine_requires_url_without_exposing_credentials() -> None:
    with pytest.raises(DatabaseConfigurationError, match="DATABASE_URL is required"):
        create_database_engine(Settings(database_url=None))


def test_settings_repr_does_not_include_database_url() -> None:
    settings = Settings(database_url="postgresql://example.invalid/database")

    assert "example.invalid" not in repr(settings)


def test_connection_check_runs_query_without_creating_tables() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    try:
        check_database_connection(engine)
        with engine.connect() as connection:
            assert not engine.dialect.get_table_names(connection)
    finally:
        engine.dispose()
