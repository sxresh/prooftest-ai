"""SQLite tests for the database-backed OIDC transaction lifecycle."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import sessionmaker

from backend.persistence.models import OIDCLoginTransaction
from backend.security.oidc_transactions import (
    OIDCTransactionError,
    OIDCTransactionService,
    browser_binding_cookie_name_from_state,
    transaction_id_from_state,
)
from backend.security.tokens import (
    PKCEVerifierCipher,
    generate_token,
    pkce_s256_challenge,
    sha256_digest,
)


@pytest.fixture
def transaction_context():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    OIDCLoginTransaction.__table__.create(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    now = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)
    cipher = PKCEVerifierCipher([Fernet.generate_key()])
    service = OIDCTransactionService(factory, cipher, clock=lambda: now)
    try:
        yield engine, factory, service, cipher, now
    finally:
        engine.dispose()


def test_create_persists_only_hashes_and_returns_pkce_challenge(transaction_context):
    engine, _factory, service, _cipher, now = transaction_context

    credentials = service.create_transaction()

    assert transaction_id_from_state(credentials.state) == credentials.transaction_id
    assert credentials.browser_binding_cookie_name == (
        f"__Host-oidc_txn_{credentials.transaction_id.hex}"
    )
    assert credentials.browser_binding_cookie_name == browser_binding_cookie_name_from_state(
        credentials.state
    )
    assert credentials.expires_at == now + timedelta(minutes=10)
    assert credentials.expires_at.tzinfo is UTC
    assert len(credentials.nonce) == 43
    assert len(credentials.browser_binding_value) == 43
    assert len(credentials.pkce_challenge) == 43
    assert not hasattr(credentials, "pkce_verifier")

    with sessionmaker(bind=engine)() as db:
        record = db.scalar(
            select(OIDCLoginTransaction).where(
                OIDCLoginTransaction.id == credentials.transaction_id
            )
        )
    assert record is not None
    assert record.state_hash == sha256_digest(credentials.state)
    assert record.nonce_hash == sha256_digest(credentials.nonce)
    assert record.browser_binding_hash == sha256_digest(credentials.browser_binding_value)
    consumed = service.consume_transaction(credentials.state, credentials.browser_binding_value)
    assert consumed is not None
    assert record.pkce_verifier_ciphertext != consumed.pkce_verifier.encode("ascii")
    assert pkce_s256_challenge(consumed.pkce_verifier) == credentials.pkce_challenge


def test_consume_succeeds_once_and_replay_fails(transaction_context):
    _engine, _factory, service, _cipher, _now = transaction_context
    credentials = service.create_transaction()

    consumed = service.consume_transaction(credentials.state, credentials.browser_binding_value)

    assert consumed is not None
    assert consumed.transaction_id == credentials.transaction_id
    assert consumed.nonce_hash
    assert consumed.pkce_verifier
    assert consumed.consumed_at.tzinfo is UTC
    assert service.consume_transaction(credentials.state, credentials.browser_binding_value) is None


@pytest.mark.parametrize("wrong_value", ["wrong-state", "", "x" * 44])
def test_invalid_state_or_binding_does_not_consume(transaction_context, wrong_value):
    _engine, factory, service, _cipher, _now = transaction_context
    credentials = service.create_transaction()

    if wrong_value == "wrong-state":
        result = service.consume_transaction(wrong_value, credentials.browser_binding_value)
    else:
        result = service.consume_transaction(credentials.state, wrong_value)

    assert result is None
    with factory() as db:
        record = db.get(OIDCLoginTransaction, credentials.transaction_id)
        assert record is not None
        assert record.consumed_at is None


def test_state_random_component_is_validated_as_part_of_complete_state(transaction_context):
    _engine, factory, service, _cipher, _now = transaction_context
    credentials = service.create_transaction()
    transaction_id, random_component = credentials.state.split(".")
    replacement = "A" if random_component[-1] != "A" else "B"
    tampered_state = f"{transaction_id}.{random_component[:-1]}{replacement}"

    assert service.consume_transaction(tampered_state, credentials.browser_binding_value) is None
    with factory() as db:
        record = db.get(OIDCLoginTransaction, credentials.transaction_id)
        assert record is not None
        assert record.consumed_at is None


def test_expired_transaction_is_not_consumed(transaction_context):
    engine, factory, _service, cipher, now = transaction_context
    create_service = OIDCTransactionService(factory, cipher, clock=lambda: now)
    credentials = create_service.create_transaction()
    expired_service = OIDCTransactionService(
        factory, cipher, clock=lambda: now + timedelta(minutes=10)
    )

    assert (
        expired_service.consume_transaction(credentials.state, credentials.browser_binding_value)
        is None
    )
    with sessionmaker(bind=engine)() as db:
        record = db.get(OIDCLoginTransaction, credentials.transaction_id)
        assert record is not None
        assert record.consumed_at is None


def test_verifier_decryption_failure_leaves_transaction_consumed(transaction_context):
    engine, factory, service, _cipher, _now = transaction_context
    credentials = service.create_transaction()
    with factory.begin() as db:
        db.execute(
            update(OIDCLoginTransaction)
            .where(OIDCLoginTransaction.id == credentials.transaction_id)
            .values(pkce_verifier_ciphertext=b"tampered")
        )

    with pytest.raises(OIDCTransactionError, match="could not be completed safely"):
        service.consume_transaction(credentials.state, credentials.browser_binding_value)

    with sessionmaker(bind=engine)() as db:
        record = db.get(OIDCLoginTransaction, credentials.transaction_id)
        assert record is not None
        assert record.consumed_at is not None


def test_state_parser_accepts_generated_state_format():
    transaction_id = UUID(int=0xABCDEF)
    state = f"{transaction_id.hex}.{generate_token(32)}"

    assert transaction_id_from_state(state) == transaction_id


@pytest.mark.parametrize(
    "state",
    [
        "not-a-state",
        f"{UUID(int=0xABCDEF).hex.upper()}.{generate_token(32)}",
        f"{UUID(int=0xABCDEF).hex[:-1]}z.{generate_token(32)}",
        f"{UUID(int=0xABCDEF).hex}.{generate_token(32)}.extra",
        f"{UUID(int=0xABCDEF).hex}.",
        f"{UUID(int=0xABCDEF).hex}.{'A' * 42}B",
        f"{UUID(int=0xABCDEF).hex}.{'A' * 42}=",
    ],
)
def test_state_parser_rejects_noncanonical_state(state):
    assert transaction_id_from_state(state) is None


def test_state_parser_rejects_non_string_input():
    assert transaction_id_from_state(None) is None
