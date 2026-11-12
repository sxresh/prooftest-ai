"""Database-backed one-time OIDC authorization transaction lifecycle."""

from __future__ import annotations

import base64
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session as ORMSession
from sqlalchemy.orm import sessionmaker

from backend.persistence.database import session_scope
from backend.persistence.models import OIDCLoginTransaction
from backend.security.tokens import (
    PKCEVerifierCipher,
    VerifierDecryptionError,
    constant_time_equal,
    generate_pkce_verifier,
    generate_token,
    pkce_s256_challenge,
    sha256_digest,
)

TRANSACTION_LIFETIME = timedelta(minutes=10)
_STATE_PATTERN = re.compile(r"([0-9a-f]{32})\.([A-Za-z0-9_-]{43})")
_RANDOM_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
_BINDING_COOKIE_PREFIX = "__Host-oidc_txn_"


class OIDCTransactionError(RuntimeError):
    """Raised when a consumed OIDC transaction cannot be completed safely."""


@dataclass(frozen=True)
class OIDCTransactionCredentials:
    """Transient authorization values; the PKCE verifier is intentionally omitted."""

    transaction_id: UUID
    state: str
    nonce: str
    browser_binding_cookie_name: str
    browser_binding_value: str
    pkce_challenge: str
    expires_at: datetime


@dataclass(frozen=True)
class ConsumedOIDCTransaction:
    """Values returned after the transaction has been committed as consumed."""

    transaction_id: UUID
    nonce_hash: bytes
    pkce_verifier: str
    consumed_at: datetime


def browser_binding_cookie_name(transaction_id: UUID) -> str:
    """Return the unique host-only cookie name associated with a transaction UUID."""
    return f"{_BINDING_COOKIE_PREFIX}{transaction_id.hex}"


def transaction_id_from_state(state: str) -> UUID | None:
    """Parse a canonical generated state or reject malformed/noncanonical values."""
    if not isinstance(state, str):
        return None
    match = _STATE_PATTERN.fullmatch(state)
    if match is None:
        return None
    uuid_hex, secret = match.groups()
    try:
        transaction_id = UUID(hex=uuid_hex)
    except ValueError:
        return None
    if transaction_id.hex != uuid_hex or not _is_generated_token(secret):
        return None
    return transaction_id


def _is_generated_token(value: str) -> bool:
    """Check the canonical unpadded Base64URL encoding of exactly 32 random bytes."""
    if not isinstance(value, str):
        return False
    if _RANDOM_TOKEN_PATTERN.fullmatch(value) is None:
        return False
    try:
        encoded = value.encode("ascii")
        decoded = base64.b64decode(encoded + b"=", altchars=b"-_", validate=True)
    except (UnicodeEncodeError, ValueError):
        return False
    return len(decoded) == 32 and base64.urlsafe_b64encode(decoded).rstrip(b"=") == encoded


def browser_binding_cookie_name_from_state(state: str) -> str | None:
    """Resolve a transaction's cookie name without exposing or storing its value."""
    transaction_id = transaction_id_from_state(state)
    return browser_binding_cookie_name(transaction_id) if transaction_id else None


class OIDCTransactionService:
    """Create and atomically consume short-lived OIDC transactions.

    PostgreSQL consumption relies on READ COMMITTED isolation: the conditional UPDATE
    locks/rechecks the row so concurrent consumers cannot both win. Expiry is always
    checked by the database predicate using an aware UTC timestamp.
    """

    def __init__(
        self,
        factory: sessionmaker[ORMSession],
        verifier_cipher: PKCEVerifierCipher,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._factory = factory
        self._verifier_cipher = verifier_cipher
        self._clock = clock

    def create_transaction(self) -> OIDCTransactionCredentials:
        """Create and persist one transaction, returning only its authorization values."""
        created_at = self._now_utc()
        transaction_id = uuid4()
        state = f"{transaction_id.hex}.{generate_token(32)}"
        nonce = generate_token(32)
        binding_value = generate_token(32)
        verifier = generate_pkce_verifier()
        challenge = pkce_s256_challenge(verifier)
        ciphertext = self._verifier_cipher.encrypt(verifier)
        expires_at = created_at + TRANSACTION_LIFETIME

        transaction = OIDCLoginTransaction(
            id=transaction_id,
            state_hash=sha256_digest(state),
            nonce_hash=sha256_digest(nonce),
            browser_binding_hash=sha256_digest(binding_value),
            pkce_verifier_ciphertext=ciphertext,
            created_at=created_at,
            expires_at=expires_at,
        )
        with session_scope(self._factory) as db:
            db.add(transaction)
            db.flush()

        return OIDCTransactionCredentials(
            transaction_id=transaction_id,
            state=state,
            nonce=nonce,
            browser_binding_cookie_name=browser_binding_cookie_name(transaction_id),
            browser_binding_value=binding_value,
            pkce_challenge=challenge,
            expires_at=expires_at,
        )

    def consume_transaction(
        self, state: str, browser_binding_value: str
    ) -> ConsumedOIDCTransaction | None:
        """Validate and consume a transaction once; decrypt verifier only after commit.

        Invalid, expired, mismatched, or replayed values return None. If ciphertext
        authentication fails after the atomic consume commits, the row remains consumed
        and a generic OIDCTransactionError is raised so callers must restart the flow.
        """
        transaction_id = transaction_id_from_state(state)
        if transaction_id is None or not _is_generated_token(browser_binding_value):
            return None
        try:
            state_hash = sha256_digest(state)
            binding_hash = sha256_digest(browser_binding_value)
        except UnicodeEncodeError:
            return None
        now = self._now_utc()

        encrypted_verifier: bytes
        nonce_hash: bytes
        consumed_at: datetime
        with session_scope(self._factory) as db:
            hashes = db.execute(
                select(
                    OIDCLoginTransaction.state_hash,
                    OIDCLoginTransaction.browser_binding_hash,
                ).where(OIDCLoginTransaction.id == transaction_id)
            ).one_or_none()
            if hashes is None:
                return None
            stored_state_hash, stored_binding_hash = hashes
            if not constant_time_equal(stored_state_hash, state_hash):
                return None
            if not constant_time_equal(stored_binding_hash, binding_hash):
                return None

            statement = (
                update(OIDCLoginTransaction)
                .where(
                    OIDCLoginTransaction.id == transaction_id,
                    OIDCLoginTransaction.state_hash == state_hash,
                    OIDCLoginTransaction.browser_binding_hash == binding_hash,
                    OIDCLoginTransaction.consumed_at.is_(None),
                    OIDCLoginTransaction.expires_at > now,
                    OIDCLoginTransaction.created_at <= now,
                )
                .values(consumed_at=now)
                .returning(
                    OIDCLoginTransaction.nonce_hash,
                    OIDCLoginTransaction.pkce_verifier_ciphertext,
                    OIDCLoginTransaction.consumed_at,
                )
                .execution_options(synchronize_session=False)
            )
            result = db.execute(statement).one_or_none()
            if result is None:
                return None
            nonce_hash, encrypted_verifier, consumed_at = result

        # PostgreSQL returns an aware timestamptz. SQLite drops tzinfo when reading
        # DateTime(timezone=True), so interpret its returned value as UTC in tests.
        consumed_at = (
            consumed_at.replace(tzinfo=UTC)
            if consumed_at.tzinfo is None or consumed_at.utcoffset() is None
            else consumed_at.astimezone(UTC)
        )

        # The context manager committed the conditional UPDATE before decryption.
        try:
            verifier = self._verifier_cipher.decrypt(encrypted_verifier)
        except VerifierDecryptionError:
            raise OIDCTransactionError("OIDC transaction could not be completed safely.") from None

        return ConsumedOIDCTransaction(
            transaction_id=transaction_id,
            nonce_hash=nonce_hash,
            pkce_verifier=verifier,
            consumed_at=consumed_at,
        )

    def _now_utc(self) -> datetime:
        value = self._clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("OIDC transaction clock must return a timezone-aware timestamp")
        return value.astimezone(UTC)
