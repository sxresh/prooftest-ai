"""Tests for authentication primitives and persistence services."""

from __future__ import annotations

import base64
import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.persistence.models import Base, User
from backend.persistence.models import Session as SessionRecord
from backend.security.sessions import CSRFService, SessionService
from backend.security.tokens import (
    CSRFKeyRing,
    CSRFTokenManager,
    PKCEVerifierCipher,
    VerifierDecryptionError,
    constant_time_equal,
    generate_pkce_verifier,
    generate_token,
    pkce_s256_challenge,
    sha256_digest,
)

TEST_FERNET_KEY = base64.urlsafe_b64encode(b"0" * 32)


class MutableClock:
    def __init__(self, value: datetime) -> None:
        self.value = value

    def __call__(self) -> datetime:
        return self.value


@pytest.fixture
def factory():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False)
    finally:
        engine.dispose()


def make_key_manager(
    current_id: str = "k1",
    *,
    keys: dict[str, bytes] | None = None,
    previous_valid_until: dict[str, datetime] | None = None,
) -> CSRFTokenManager:
    return CSRFTokenManager(
        CSRFKeyRing(
            current_key_id=current_id,
            keys=keys or {current_id: b"a" * 32},
            previous_valid_until=previous_valid_until or {},
        )
    )


def create_owner(factory) -> User:
    with factory() as db:
        user = User(oidc_issuer="issuer", oidc_subject=f"subject-{uuid4()}")
        db.add(user)
        db.commit()
        return user


def get_record(factory, session_id):
    with factory() as db:
        return db.get(SessionRecord, session_id)


def test_random_tokens_hashing_and_constant_time_helpers() -> None:
    tokens = {generate_token(32) for _ in range(20)}
    assert len(tokens) == 20
    assert all(re.fullmatch(r"[A-Za-z0-9_-]{43}", token) for token in tokens)
    token = next(iter(tokens))
    assert len(base64.urlsafe_b64decode(token + "=")) == 32
    assert sha256_digest(token) == sha256_digest(token.encode("ascii"))
    assert constant_time_equal(b"same", b"same")
    assert not constant_time_equal(b"same", b"different")


def test_pkce_verifier_and_s256_challenge() -> None:
    known_verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert pkce_s256_challenge(known_verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    verifier = generate_pkce_verifier()
    assert len(verifier) == 43
    assert len(pkce_s256_challenge(verifier)) == 43
    with pytest.raises(ValueError):
        pkce_s256_challenge("short")


def test_pkce_verifier_authenticated_encryption_and_tamper_rejection() -> None:
    cipher = PKCEVerifierCipher([TEST_FERNET_KEY])
    verifier = generate_pkce_verifier()
    encrypted = cipher.encrypt(verifier)
    assert verifier.encode("ascii") not in encrypted
    assert cipher.decrypt(encrypted) == verifier
    corrupted = encrypted[:-2] + (b"AA" if encrypted[-2:] != b"AA" else b"BB")
    with pytest.raises(VerifierDecryptionError):
        cipher.decrypt(corrupted)


def test_session_creation_persists_hashes_only_and_validation(factory) -> None:
    owner = create_owner(factory)
    key_manager = make_key_manager()
    service = SessionService(factory, key_manager)
    credentials = service.create_session(owner.id)

    stored = get_record(factory, credentials.session_id)
    assert stored.token_hash == sha256_digest(credentials.session_token)
    assert stored.token_hash != credentials.session_token.encode("ascii")
    assert stored.csrf_token_hash == sha256_digest(credentials.csrf_token)
    assert stored.csrf_token_hash != credentials.csrf_token.encode("ascii")
    assert service.validate_session(credentials.session_token, touch=False) is not None
    assert service.validate_session(generate_token(), touch=False) is None


def test_session_idle_expiry_and_no_touch_validation(factory) -> None:
    now = datetime(2026, 11, 12, tzinfo=UTC)
    clock = MutableClock(now)
    owner = create_owner(factory)
    service = SessionService(factory, make_key_manager(), clock=clock)
    credentials = service.create_session(owner.id)
    original_expiry = get_record(factory, credentials.session_id).expires_at

    clock.value += timedelta(minutes=10)
    assert service.validate_session(credentials.session_token, touch=False) is not None
    assert get_record(factory, credentials.session_id).expires_at == original_expiry

    clock.value = now + timedelta(minutes=31)
    assert service.validate_session(credentials.session_token, touch=False) is None


def test_session_absolute_expiry_caps_idle_extension(factory) -> None:
    now = datetime(2026, 11, 12, tzinfo=UTC)
    clock = MutableClock(now)
    owner = create_owner(factory)
    service = SessionService(factory, make_key_manager(), clock=clock)
    credentials = service.create_session(owner.id)

    for minute in range(29, 12 * 60, 29):
        clock.value = now + timedelta(minutes=minute)
        assert service.validate_session(credentials.session_token) is not None
    clock.value = now + timedelta(hours=11, minutes=45)
    assert service.validate_session(credentials.session_token) is not None
    stored = get_record(factory, credentials.session_id)
    assert stored.expires_at.replace(tzinfo=UTC) == now + timedelta(hours=12)

    clock.value = now + timedelta(hours=12)
    assert service.validate_session(credentials.session_token) is None


def test_concurrent_out_of_order_expiry_updates_are_monotonic(factory) -> None:
    now = datetime(2026, 11, 12, tzinfo=UTC)
    clock = MutableClock(now)
    owner = create_owner(factory)
    service = SessionService(factory, make_key_manager(), clock=clock)
    credentials = service.create_session(owner.id)

    clock.value = now + timedelta(minutes=10)
    updated_session = service.validate_session(credentials.session_token)
    assert updated_session is not None
    later_expiry = get_record(factory, credentials.session_id).expires_at
    assert updated_session.expires_at == later_expiry

    clock.value = now + timedelta(minutes=5)
    older_request_session = service.validate_session(credentials.session_token)
    assert older_request_session is not None
    assert older_request_session.expires_at == later_expiry
    assert get_record(factory, credentials.session_id).expires_at == later_expiry


def test_session_revocation_and_clear_interface(factory) -> None:
    owner = create_owner(factory)
    service = SessionService(factory, make_key_manager())
    credentials = service.create_session(owner.id)
    assert service.clear_session(credentials.session_token)
    assert service.validate_session(credentials.session_token) is None
    assert not service.revoke_session(credentials.session_token)


def test_csrf_verification_and_bootstrap_do_not_extend_session(factory) -> None:
    owner = create_owner(factory)
    manager = make_key_manager()
    session_service = SessionService(factory, manager)
    credentials = session_service.create_session(owner.id)
    csrf_service = CSRFService(factory, manager)
    before = get_record(factory, credentials.session_id).expires_at

    assert csrf_service.get_token(credentials.session_token) == credentials.csrf_token
    assert csrf_service.verify(credentials.session_token, credentials.csrf_token).valid
    assert not csrf_service.verify(credentials.session_token, "invalid").valid
    assert get_record(factory, credentials.session_id).expires_at == before


def test_csrf_key_rotation_migrates_hash_and_returns_replacement(factory) -> None:
    now = datetime(2026, 11, 12, tzinfo=UTC)
    clock = MutableClock(now)
    owner = create_owner(factory)
    old_manager = make_key_manager("old", keys={"old": b"o" * 32})
    credentials = SessionService(factory, old_manager, clock=clock).create_session(owner.id)
    old_hash = get_record(factory, credentials.session_id).csrf_token_hash

    rotated_manager = make_key_manager(
        "new",
        keys={"new": b"n" * 32, "old": b"o" * 32},
        previous_valid_until={"old": now + timedelta(hours=12)},
    )
    csrf_service = CSRFService(factory, rotated_manager, clock=clock)
    result = csrf_service.verify(credentials.session_token, credentials.csrf_token)

    assert result.valid
    assert result.replacement_token == rotated_manager.issue(credentials.session_token)
    stored = get_record(factory, credentials.session_id)
    assert stored.csrf_token_hash != old_hash
    assert stored.csrf_token_hash == sha256_digest(result.replacement_token)
    assert csrf_service.verify(credentials.session_token, result.replacement_token).valid


def test_expired_previous_csrf_key_is_rejected() -> None:
    now = datetime(2026, 11, 12, tzinfo=UTC)
    old_manager = make_key_manager("old", keys={"old": b"o" * 32})
    raw_session_token = generate_token(32)
    old_token = old_manager.issue(raw_session_token)
    rotated_manager = make_key_manager(
        "new",
        keys={"new": b"n" * 32, "old": b"o" * 32},
        previous_valid_until={"old": now - timedelta(seconds=1)},
    )
    assert rotated_manager.validate(raw_session_token, old_token, now=now) is None


def test_concurrent_csrf_rotation_fails_closed_for_stale_token(factory) -> None:
    now = datetime(2026, 11, 12, tzinfo=UTC)
    clock = MutableClock(now)
    owner = create_owner(factory)
    old_manager = make_key_manager("old", keys={"old": b"o" * 32})
    credentials = SessionService(factory, old_manager, clock=clock).create_session(owner.id)
    rotated_manager = make_key_manager(
        "new",
        keys={"new": b"n" * 32, "old": b"o" * 32},
        previous_valid_until={"old": now + timedelta(hours=1)},
    )
    csrf_service = CSRFService(factory, rotated_manager, clock=clock)

    first = csrf_service.verify(credentials.session_token, credentials.csrf_token)
    second = csrf_service.verify(credentials.session_token, credentials.csrf_token)
    assert first.valid and first.replacement_token is not None
    assert not second.valid


def test_csrf_bootstrap_rotates_hash_without_extending_session(factory) -> None:
    now = datetime(2026, 11, 12, tzinfo=UTC)
    clock = MutableClock(now)
    owner = create_owner(factory)
    old_manager = make_key_manager("old", keys={"old": b"o" * 32})
    credentials = SessionService(factory, old_manager, clock=clock).create_session(owner.id)
    rotated_manager = make_key_manager("new", keys={"new": b"n" * 32})
    csrf_service = CSRFService(factory, rotated_manager, clock=clock)
    old_expiry = get_record(factory, credentials.session_id).expires_at

    new_token = csrf_service.get_token(credentials.session_token)
    assert new_token == rotated_manager.issue(credentials.session_token)
    assert get_record(factory, credentials.session_id).csrf_token_hash == sha256_digest(new_token)
    assert get_record(factory, credentials.session_id).expires_at == old_expiry


def test_security_services_do_not_log_raw_credentials(factory, caplog) -> None:
    owner = create_owner(factory)
    manager = make_key_manager()
    credentials = SessionService(factory, manager).create_session(owner.id)
    csrf_service = CSRFService(factory, manager)
    csrf_service.verify(credentials.session_token, credentials.csrf_token)
    assert credentials.session_token not in caplog.text
    assert credentials.csrf_token not in caplog.text
