"""Tests for verified OIDC identity persistence."""

from __future__ import annotations

from uuid import UUID

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.persistence.identities import IdentityService
from backend.persistence.models import User


@pytest.fixture
def identity_factory():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    User.__table__.create(engine)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False)
    finally:
        engine.dispose()


def test_identity_service_finds_or_creates_only_issuer_subject(identity_factory):
    service = IdentityService(identity_factory)

    first_id = service.get_or_create_user_id("https://issuer.example", "subject-1")
    second_id = service.get_or_create_user_id("https://issuer.example", "subject-1")
    different_subject_id = service.get_or_create_user_id("https://issuer.example", "subject-2")
    different_issuer_id = service.get_or_create_user_id("https://other.example", "subject-1")

    assert first_id == second_id
    assert len({first_id, different_subject_id, different_issuer_id}) == 3
    assert isinstance(first_id, UUID)
    with identity_factory() as db:
        assert len(db.scalars(select(User)).all()) == 3


def test_identity_service_recovers_from_concurrent_unique_insert(identity_factory, monkeypatch):
    service = IdentityService(identity_factory)
    with identity_factory.begin() as db:
        winner = User(oidc_issuer="https://issuer.example", oidc_subject="subject-race")
        db.add(winner)
        db.flush()
        winner_id = winner.id

    original_find = service._find_user_id
    calls = 0

    def stale_first_read(db, issuer: str, subject: str):
        nonlocal calls
        calls += 1
        if calls == 1:
            return None
        return original_find(db, issuer, subject)

    monkeypatch.setattr(service, "_find_user_id", stale_first_read)

    assert service.get_or_create_user_id("https://issuer.example", "subject-race") == winner_id
    assert calls == 2
    with identity_factory() as db:
        assert len(db.scalars(select(User)).all()) == 1
