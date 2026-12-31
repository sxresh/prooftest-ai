import certifi
import pytest
from sqlalchemy.engine import make_url

from backend.core.config import Settings, SettingsConfigurationError, migration_database_url
from backend.persistence.database import DatabaseConfigurationError, create_database_engine

DIRECT = "postgresql://app:test%40pw%25@ep-demo.us-east-2.aws.neon.tech/neondb"
POOL = DIRECT.replace("ep-demo.", "ep-demo-pooler.") + "?sslmode=require&channel_binding=require"


@pytest.mark.parametrize("url", [DIRECT, POOL])
def test_neon_engine(url):
    engine = create_database_engine(Settings(environment="production", database_url=url))
    try:
        assert engine.url.drivername == "postgresql+psycopg"
        assert engine.url.password == "test@pw%"
        assert engine.url.query == dict(
            sslmode="verify-full", sslrootcert=certifi.where(), channel_binding="require"
        )
        assert engine.pool.size() == 2
        assert engine.hide_parameters
        from sqlalchemy import event

        @event.listens_for(engine, "do_connect")
        def observe(dialect, record, args, kwargs):
            assert kwargs["connect_timeout"] == 10
            assert ("prepare_threshold" in kwargs) == (url == POOL)
            assert kwargs.get("prepare_threshold") is None
            raise RuntimeError("offline")

        with pytest.raises(RuntimeError, match="offline"):
            engine.connect()
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "query",
    [
        "host=example.org",
        "hostaddr=127.0.0.1",
        "service=x",
        "sslmode=disable",
        "sslrootcert=bad",
        "channel_binding=disable",
        "sslmode=require&sslmode=require",
    ],
)
def test_neon_reject_unsafe_options(query):
    with pytest.raises(DatabaseConfigurationError) as exc:
        create_database_engine(Settings(environment="prod", database_url=DIRECT + "?" + query))
    assert "test@" not in str(exc.value)


@pytest.mark.parametrize("direct", [None, POOL, DIRECT + "2", DIRECT.replace("demo", "other")])
def test_reject_wrong_target(monkeypatch, direct):
    monkeypatch.setenv("DATABASE_URL", POOL)
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    if direct:
        monkeypatch.setenv("MIGRATION_DATABASE_URL", direct)
    with pytest.raises(SettingsConfigurationError):
        migration_database_url()


def test_direct_migration(monkeypatch):
    monkeypatch.setenv("PROOFTEST_ENVIRONMENT", "production")
    monkeypatch.setenv("DATABASE_URL", POOL)
    monkeypatch.setenv("MIGRATION_DATABASE_URL", DIRECT.replace("app:", "owner:"))
    db = make_url(migration_database_url())
    assert db.username == "owner"
    assert db.host == make_url(DIRECT).host
    assert db.query["sslmode"] == "verify-full"


@pytest.mark.parametrize("result,code", [(True, 0), (False, 2), (None, 1)])
def test_probe_status(monkeypatch, capsys, result, code):
    from scripts import check_neon

    calls = []

    def fake_probe(url, head):
        calls.append(url)
        if result is None:
            raise RuntimeError(DIRECT)
        return result

    monkeypatch.setattr(
        check_neon,
        "dotenv_values",
        lambda *a, **kw: {"DATABASE_URL": POOL, "MIGRATION_DATABASE_URL": DIRECT},
    )
    monkeypatch.setattr(check_neon, "probe", fake_probe)
    assert check_neon.main() == code
    assert len(calls) == (1 if code == 1 else 2)
    assert "test%40" not in capsys.readouterr().out
