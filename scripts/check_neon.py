"""Read-only Neon connectivity and migration readiness probe."""

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from dotenv import dotenv_values
from sqlalchemy import text
from sqlalchemy.engine import make_url

from backend.core.config import PROJECT_ROOT, Settings, is_neon_host, migration_target
from backend.persistence.database import create_database_engine


def probe(url: str, head: str) -> bool:
    engine = create_database_engine(Settings(environment="production", database_url=url))
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            if not conn.connection.driver_connection.pgconn.ssl_in_use:
                raise RuntimeError("TLS required")
            if conn.scalar(text("SELECT to_regclass('public.alembic_version')")) is None:
                return False
            return conn.scalars(text("SELECT version_num FROM public.alembic_version")).all() == [
                head
            ]
    finally:
        engine.dispose()


def main() -> int:
    stage = "profile"
    try:
        path = Path.home() / ".prooftest-neon.env"
        values = dotenv_values(path, interpolate=False)
        url = values["DATABASE_URL"]
        direct = migration_target(url, values["MIGRATION_DATABASE_URL"], "production")
        host = make_url(url).host
        if not is_neon_host(host) or not host.split(".")[0].endswith("-pooler"):
            raise ValueError("Pooled Neon URL required")
        head = ScriptDirectory.from_config(
            Config(str(PROJECT_ROOT / "alembic.ini"))
        ).get_current_head()
        ready = True
        for stage, target in [("runtime", url), ("migration", direct)]:
            current = probe(target, head)
            print(
                stage, "TLS OK", "revision current" if current else "revision missing or outdated"
            )
            ready &= current
        return 0 if ready else 2
    except Exception:
        print(stage, "check failed. Connection details withheld.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
