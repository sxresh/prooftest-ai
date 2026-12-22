"""Bounded persistence cleanup for authentication and retained records."""

from __future__ import annotations

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session as ORMSession
from sqlalchemy.orm import sessionmaker

from backend.core.config import (
    DEFAULT_RETENTION_CLEANUP_BATCH_SIZE,
    MAX_RETENTION_CLEANUP_BATCH_SIZE,
)
from backend.persistence.database import session_scope
from backend.persistence.models import OIDCLoginTransaction, Session


def validate_retention_cleanup_batch_size(batch_size: int) -> None:
    if (
        not isinstance(batch_size, int)
        or isinstance(batch_size, bool)
        or not 1 <= batch_size <= MAX_RETENTION_CLEANUP_BATCH_SIZE
    ):
        raise ValueError(
            "Retention cleanup batch size must be between 1 and "
            f"{MAX_RETENTION_CLEANUP_BATCH_SIZE}."
        )


def require_postgresql_retention_cleanup(db: ORMSession) -> None:
    if db.get_bind().dialect.name != "postgresql":
        raise RuntimeError("Retention cleanup requires PostgreSQL.")


class AuthenticationRetentionRepository:
    """Delete only expired or consumed authentication records in bounded batches."""

    def __init__(self, factory: sessionmaker[ORMSession]) -> None:
        self._factory = factory

    def delete_expired_sessions(
        self, batch_size: int = DEFAULT_RETENTION_CLEANUP_BATCH_SIZE
    ) -> int:
        """Delete expired or revoked sessions without touching active sessions."""
        validate_retention_cleanup_batch_size(batch_size)
        with session_scope(self._factory) as db:
            require_postgresql_retention_cleanup(db)
            eligible_ids = (
                select(Session.id)
                .where(
                    or_(
                        Session.expires_at <= func.current_timestamp(),
                        Session.revoked_at.is_not(None),
                    )
                )
                .order_by(func.coalesce(Session.revoked_at, Session.expires_at), Session.id)
                .limit(batch_size)
                .with_for_update(skip_locked=True)
                .cte("expired_session_batch")
            )
            result = db.execute(
                delete(Session)
                .where(Session.id.in_(select(eligible_ids.c.id)))
                .execution_options(synchronize_session=False)
            )
            return max(result.rowcount or 0, 0)

    def delete_expired_oidc_transactions(
        self, batch_size: int = DEFAULT_RETENTION_CLEANUP_BATCH_SIZE
    ) -> int:
        """Delete expired or consumed one-time OIDC transactions in bounded batches."""
        validate_retention_cleanup_batch_size(batch_size)
        with session_scope(self._factory) as db:
            require_postgresql_retention_cleanup(db)
            eligible_ids = (
                select(OIDCLoginTransaction.id)
                .where(
                    or_(
                        OIDCLoginTransaction.expires_at <= func.current_timestamp(),
                        OIDCLoginTransaction.consumed_at.is_not(None),
                    )
                )
                .order_by(
                    func.coalesce(
                        OIDCLoginTransaction.consumed_at,
                        OIDCLoginTransaction.expires_at,
                    ),
                    OIDCLoginTransaction.id,
                )
                .limit(batch_size)
                .with_for_update(skip_locked=True)
                .cte("expired_oidc_transaction_batch")
            )
            result = db.execute(
                delete(OIDCLoginTransaction)
                .where(OIDCLoginTransaction.id.in_(select(eligible_ids.c.id)))
                .execution_options(synchronize_session=False)
            )
            return max(result.rowcount or 0, 0)
