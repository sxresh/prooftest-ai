"""Persistence operations for verified external identities."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as ORMSession
from sqlalchemy.orm import sessionmaker

from backend.persistence.database import session_scope
from backend.persistence.models import User


class IdentityService:
    """Resolve users exclusively by the provider issuer and subject pair."""

    def __init__(self, factory: sessionmaker[ORMSession]) -> None:
        self._factory = factory

    def get_or_create_user_id(self, issuer: str, subject: str) -> UUID:
        """Return the existing identity or create it, resolving concurrent inserts."""
        try:
            with session_scope(self._factory) as db:
                user_id = self._find_user_id(db, issuer, subject)
                if user_id is not None:
                    return user_id

                user = User(oidc_issuer=issuer, oidc_subject=subject)
                db.add(user)
                db.flush()
                return user.id
        except IntegrityError:
            # A competing first login may have inserted this issuer/subject pair.
            with self._factory() as db:
                user_id = self._find_user_id(db, issuer, subject)
            if user_id is not None:
                return user_id
            raise

    def _find_user_id(self, db: ORMSession, issuer: str, subject: str) -> UUID | None:
        return db.scalar(
            select(User.id).where(
                User.oidc_issuer == issuer,
                User.oidc_subject == subject,
            )
        )
