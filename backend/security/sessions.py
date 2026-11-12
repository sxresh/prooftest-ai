"""Persistent browser-session and CSRF services; raw credentials are returned only once."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import case, select, update
from sqlalchemy.orm import Session as ORMSession
from sqlalchemy.orm import sessionmaker

from backend.persistence.database import session_scope
from backend.persistence.models import Session as SessionRecord
from backend.security.tokens import (
    CSRFTokenManager,
    constant_time_equal,
    generate_token,
    session_token_digest,
    sha256_digest,
)

IDLE_TIMEOUT = timedelta(minutes=30)
ABSOLUTE_LIFETIME = timedelta(hours=12)


@dataclass(frozen=True)
class CreatedSession:
    """One-time session credentials for the caller to place in secure cookies."""

    session_id: UUID
    session_token: str
    csrf_token: str
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class CSRFVerification:
    """CSRF validation result and an optional replacement token after key rotation."""

    valid: bool
    replacement_token: str | None = None


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class SessionService:
    """Create, validate, extend, and revoke persisted sessions."""

    def __init__(
        self,
        factory: sessionmaker[ORMSession],
        csrf_tokens: CSRFTokenManager,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._factory = factory
        self._csrf_tokens = csrf_tokens
        self._clock = clock

    def create_session(self, user_id: UUID) -> CreatedSession:
        now = _aware_utc(self._clock())
        raw_token = generate_token(32)
        csrf_token = self._csrf_tokens.issue(raw_token)
        expires_at = min(now + IDLE_TIMEOUT, now + ABSOLUTE_LIFETIME)
        with session_scope(self._factory) as db:
            record = SessionRecord(
                user_id=user_id,
                token_hash=session_token_digest(raw_token),
                csrf_token_hash=sha256_digest(csrf_token),
                created_at=now,
                expires_at=expires_at,
            )
            db.add(record)
            db.flush()
            return CreatedSession(record.id, raw_token, csrf_token, now, expires_at)

    def validate_session(self, raw_token: str, *, touch: bool = True) -> SessionRecord | None:
        """Return an active session; touch updates idle expiry atomically when requested."""
        now = _aware_utc(self._clock())
        try:
            token_hash = session_token_digest(raw_token)
        except ValueError:
            return None
        with session_scope(self._factory) as db:
            record = db.scalar(
                select(SessionRecord).where(
                    SessionRecord.token_hash == token_hash,
                    SessionRecord.revoked_at.is_(None),
                    SessionRecord.expires_at > now,
                )
            )
            if record is None:
                return None
            created_at = _aware_utc(record.created_at)
            absolute_expiry = created_at + ABSOLUTE_LIFETIME
            if now >= absolute_expiry:
                return None
            if not touch:
                return record

            target_expiry = min(now + IDLE_TIMEOUT, absolute_expiry)
            result = db.execute(
                update(SessionRecord)
                .where(
                    SessionRecord.id == record.id,
                    SessionRecord.revoked_at.is_(None),
                    SessionRecord.expires_at > now,
                    SessionRecord.created_at > now - ABSOLUTE_LIFETIME,
                )
                .values(
                    expires_at=case(
                        (SessionRecord.expires_at < target_expiry, target_expiry),
                        else_=SessionRecord.expires_at,
                    )
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:
                return None
            # The SQL UPDATE is authoritative; refresh because synchronization is disabled.
            db.refresh(record, attribute_names=["expires_at"])
            return record

    def revoke_session(self, raw_token: str) -> bool:
        """Revoke the matching session, including one already past its idle expiry."""
        now = _aware_utc(self._clock())
        try:
            token_hash = session_token_digest(raw_token)
        except ValueError:
            return False
        with session_scope(self._factory) as db:
            result = db.execute(
                update(SessionRecord)
                .where(
                    SessionRecord.token_hash == token_hash,
                    SessionRecord.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            return result.rowcount == 1

    def clear_session(self, raw_token: str) -> bool:
        """Service-layer logout operation; HTTP cookie clearing belongs to the API layer."""
        try:
            return self.revoke_session(raw_token)
        except ValueError:
            return False


class CSRFService:
    """Persist only CSRF token hashes and rotate them conditionally during key changes."""

    def __init__(
        self,
        factory: sessionmaker[ORMSession],
        csrf_tokens: CSRFTokenManager,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._factory = factory
        self._csrf_tokens = csrf_tokens
        self._clock = clock

    def get_token(self, raw_session_token: str) -> str | None:
        """Return the current CSRF token without extending the session idle expiry."""
        now = _aware_utc(self._clock())
        try:
            token_hash = session_token_digest(raw_session_token)
            current_token = self._csrf_tokens.issue(raw_session_token)
        except ValueError:
            return None
        current_hash = sha256_digest(current_token)
        with session_scope(self._factory) as db:
            record = self._active_record(db, token_hash, now)
            if record is None:
                return None
            old_hash = record.csrf_token_hash
            if constant_time_equal(old_hash, current_hash):
                return current_token
            result = self._rotate_hash(db, record.id, old_hash, current_hash, now)
            return current_token if result.rowcount == 1 else None

    def verify(self, raw_session_token: str, presented_token: str) -> CSRFVerification:
        """Verify CSRF proof and rotate a previous-key token with a compare-and-swap update."""
        now = _aware_utc(self._clock())
        try:
            session_hash = session_token_digest(raw_session_token)
        except ValueError:
            return CSRFVerification(False)
        key_id = self._csrf_tokens.validate(raw_session_token, presented_token, now=now)
        if key_id is None:
            return CSRFVerification(False)
        presented_hash = sha256_digest(presented_token)
        current_token = self._csrf_tokens.issue(raw_session_token)
        current_hash = sha256_digest(current_token)
        with session_scope(self._factory) as db:
            record = self._active_record(db, session_hash, now)
            if record is None or not constant_time_equal(record.csrf_token_hash, presented_hash):
                return CSRFVerification(False)
            if key_id == self._csrf_tokens.current_key_id:
                return CSRFVerification(True)
            result = self._rotate_hash(db, record.id, presented_hash, current_hash, now)
            if result.rowcount != 1:
                return CSRFVerification(False)
            return CSRFVerification(True, current_token)

    @staticmethod
    def _active_record(db: ORMSession, token_hash: bytes, now: datetime) -> SessionRecord | None:
        record = db.scalar(
            select(SessionRecord).where(
                SessionRecord.token_hash == token_hash,
                SessionRecord.revoked_at.is_(None),
                SessionRecord.expires_at > now,
            )
        )
        if record is None or now >= _aware_utc(record.created_at) + ABSOLUTE_LIFETIME:
            return None
        return record

    @staticmethod
    def _rotate_hash(
        db: ORMSession,
        session_id: UUID,
        expected_hash: bytes,
        replacement_hash: bytes,
        now: datetime,
    ):
        return db.execute(
            update(SessionRecord)
            .where(
                SessionRecord.id == session_id,
                SessionRecord.csrf_token_hash == expected_hash,
                SessionRecord.revoked_at.is_(None),
                SessionRecord.expires_at > now,
                SessionRecord.created_at > now - ABSOLUTE_LIFETIME,
            )
            .values(csrf_token_hash=replacement_hash)
            .execution_options(synchronize_session=False)
        )
