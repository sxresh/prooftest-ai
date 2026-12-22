"""Persistence model integrity, ownership, and migration tests."""

from __future__ import annotations

import ast
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as ORMSession
from sqlalchemy.orm import sessionmaker

from backend.persistence.database import session_scope
from backend.persistence.models import (
    AIUsageCall,
    Analysis,
    Base,
    Finding,
    OIDCLoginTransaction,
    Session,
    Suggestion,
    User,
)

MIGRATION_PATH = (
    Path(__file__).parents[1]
    / "backend"
    / "persistence"
    / "migrations"
    / "versions"
    / "20261112_0001_initial_mvp_schema.py"
)
OIDC_MIGRATION_PATH = (
    Path(__file__).parents[1]
    / "backend"
    / "persistence"
    / "migrations"
    / "versions"
    / "20261112_0002_oidc_login_transactions.py"
)
AUTH_RETENTION_MIGRATION_PATH = (
    Path(__file__).parents[1]
    / "backend"
    / "persistence"
    / "migrations"
    / "versions"
    / "20261221_0003_auth_retention_indexes.py"
)


@pytest.fixture
def engine():
    test_engine = create_engine("sqlite+pysqlite:///:memory:")

    @event.listens_for(test_engine, "connect")
    def enable_sqlite_foreign_keys(connection, _record) -> None:
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(test_engine)
    try:
        yield test_engine
    finally:
        test_engine.dispose()


def make_analysis(owner_id, *, status="processing", include_ai=False):
    now = datetime.now(UTC)
    return Analysis(
        owner_user_id=owner_id,
        status=status,
        source_kind="text",
        source_name="sample.py",
        include_ai_explanation=include_ai,
        created_at=now,
        lease_expires_at=now + timedelta(seconds=20) if status == "processing" else None,
        finished_at=now if status != "processing" else None,
        retention_expires_at=(now + timedelta(hours=24))
        if status == "failed"
        else (now + timedelta(days=30) if status == "completed" else None),
        ai_status="pending" if include_ai else "not_requested",
        ai_reserved_cost_usd=Decimal("0"),
    )


def test_model_tables_and_approved_status_values(engine) -> None:
    assert set(Base.metadata.tables) == {
        "users",
        "sessions",
        "oidc_login_transactions",
        "analyses",
        "findings",
        "suggestions",
        "ai_usage_calls",
    }
    with ORMSession(engine) as db:
        user = User(oidc_issuer="https://accounts.google.com", oidc_subject="subject-1")
        db.add(user)
        db.flush()
        analysis = make_analysis(user.id, include_ai=True)
        db.add(analysis)
        db.commit()
        assert analysis.ai_status == "pending"


def test_model_check_constraints_reject_invalid_identity_source_and_status(engine) -> None:
    with ORMSession(engine) as db:
        user = User(oidc_issuer="issuer", oidc_subject="subject")
        db.add(user)
        db.commit()
        db.add(User(oidc_issuer="issuer", oidc_subject="subject"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        for bad_source, bad_ai_status in (("github", "not_requested"), ("text", "unknown")):
            invalid = make_analysis(user.id)
            invalid.source_kind = bad_source
            invalid.ai_status = bad_ai_status
            db.add(invalid)
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()


def test_session_hash_and_expiry_constraints(engine) -> None:
    with ORMSession(engine) as db:
        user = User(oidc_issuer="issuer", oidc_subject="subject")
        db.add(user)
        db.flush()
        now = datetime.now(UTC)
        db.add(
            Session(
                user_id=user.id,
                token_hash=b"too-short",
                csrf_token_hash=b"c" * 32,
                created_at=now,
                expires_at=now + timedelta(hours=1),
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()


def test_oidc_transaction_hash_expiry_and_single_use_constraints(engine) -> None:
    now = datetime.now(UTC)
    with ORMSession(engine) as db:
        valid = OIDCLoginTransaction(
            state_hash=b"s" * 32,
            nonce_hash=b"n" * 32,
            browser_binding_hash=b"b" * 32,
            pkce_verifier_ciphertext=b"encrypted-verifier",
            created_at=now,
            expires_at=now + timedelta(minutes=10),
        )
        db.add(valid)
        db.commit()

        duplicate_state = OIDCLoginTransaction(
            state_hash=b"s" * 32,
            nonce_hash=b"m" * 32,
            browser_binding_hash=b"c" * 32,
            pkce_verifier_ciphertext=b"ciphertext",
            created_at=now,
            expires_at=now + timedelta(minutes=10),
        )
        db.add(duplicate_state)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        for field_name in ("state_hash", "nonce_hash", "browser_binding_hash"):
            invalid_hash = OIDCLoginTransaction(
                state_hash=b"s" * 32,
                nonce_hash=b"n" * 32,
                browser_binding_hash=b"b" * 32,
                pkce_verifier_ciphertext=b"ciphertext",
                created_at=now,
                expires_at=now + timedelta(minutes=10),
            )
            setattr(invalid_hash, field_name, b"short")
            db.add(invalid_hash)
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()

        invalid_expiry = OIDCLoginTransaction(
            state_hash=b"x" * 32,
            nonce_hash=b"y" * 32,
            browser_binding_hash=b"z" * 32,
            pkce_verifier_ciphertext=b"ciphertext",
            created_at=now,
            expires_at=now,
        )
        db.add(invalid_expiry)
        with pytest.raises(IntegrityError):
            db.commit()


def test_owner_relationships_and_account_delete_cascades(engine) -> None:
    with ORMSession(engine) as db:
        owner = User(oidc_issuer="issuer", oidc_subject="owner")
        other = User(oidc_issuer="issuer", oidc_subject="other")
        db.add_all([owner, other])
        db.flush()
        analysis = make_analysis(owner.id, status="completed")
        analysis.findings.append(
            Finding(
                ordinal=0,
                category="static_analysis",
                rule_id="AST100",
                origin="python_ast",
                severity="info",
                title="Example",
                description="A bounded finding.",
                line_number=1,
                column_number=1,
            )
        )
        analysis.suggestions.append(
            Suggestion(
                ordinal=0, text="Advisory only", advisory=True, model_identifier="gemini-test"
            )
        )
        usage_created_at = datetime.now(UTC)
        analysis.ai_usage_calls.append(
            AIUsageCall(
                day_utc=datetime.now(UTC).date(),
                state="completed",
                reserved_cost_usd=Decimal("0.010000"),
                actual_cost_usd=Decimal("0.005000"),
                model_identifier="gemini-test",
                created_at=usage_created_at,
                call_started_at=usage_created_at + timedelta(seconds=1),
                finished_at=usage_created_at + timedelta(seconds=2),
                retention_expires_at=datetime.now(UTC) + timedelta(days=40),
            )
        )
        owner.analyses.append(analysis)
        db.commit()

        assert analysis.owner is owner
        assert owner.analyses == [analysis]
        assert db.scalar(select(Analysis).where(Analysis.owner_user_id == other.id)) is None
        usage_id = analysis.ai_usage_calls[0].id
        db.delete(owner)
        db.commit()

        assert db.get(User, owner.id) is None
        assert db.get(Analysis, analysis.id) is None
        assert db.scalar(select(Finding).where(Finding.analysis_id == analysis.id)) is None
        assert db.scalar(select(Suggestion).where(Suggestion.analysis_id == analysis.id)) is None
        assert db.get(AIUsageCall, usage_id).analysis_id is None


def test_finding_and_suggestion_ordinal_limits(engine) -> None:
    with ORMSession(engine) as db:
        owner = User(oidc_issuer="issuer", oidc_subject="subject")
        db.add(owner)
        db.flush()
        analysis = make_analysis(owner.id, status="completed")
        db.add(analysis)
        db.flush()
        valid_findings = [
            Finding(
                analysis_id=analysis.id,
                ordinal=ordinal,
                category="static_analysis",
                rule_id="RUF100",
                origin="ruff",
                severity="warning",
                title="Title",
                description="Description",
                line_number=1,
                column_number=1,
            )
            for ordinal in range(100)
        ]
        db.add_all(valid_findings)
        db.commit()
        db.add(
            Finding(
                analysis_id=analysis.id,
                ordinal=100,
                category="static_analysis",
                rule_id="RUF100",
                origin="ruff",
                severity="warning",
                title="Overflow",
                description="Description",
                line_number=1,
                column_number=1,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        db.add_all(
            [
                Suggestion(
                    analysis_id=analysis.id,
                    ordinal=ordinal,
                    text="Suggestion",
                    advisory=True,
                    model_identifier="gemini-test",
                )
                for ordinal in range(10)
            ]
        )
        db.commit()
        db.add(
            Suggestion(
                analysis_id=analysis.id,
                ordinal=10,
                text="Overflow",
                advisory=True,
                model_identifier="gemini-test",
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()


def test_analysis_lifecycle_rejects_missing_lease_or_retention(engine) -> None:
    with ORMSession(engine) as db:
        owner = User(oidc_issuer="issuer", oidc_subject="subject")
        db.add(owner)
        db.commit()
        invalid = make_analysis(owner.id)
        invalid.lease_expires_at = None
        db.add(invalid)
        with pytest.raises(IntegrityError):
            db.commit()

        db.rollback()
        valid_failed_attempt = make_analysis(owner.id, status="failed")
        valid_failed_attempt.source_name = None
        db.add(valid_failed_attempt)
        db.commit()

        invalid_completed_analysis = make_analysis(owner.id, status="completed")
        invalid_completed_analysis.source_name = None
        db.add(invalid_completed_analysis)
        with pytest.raises(IntegrityError):
            db.commit()


def test_session_scope_commits_rolls_back_and_closes(engine) -> None:
    class CloseTrackingSession(ORMSession):
        closed_by_scope = False

        def close(self) -> None:
            self.closed_by_scope = True
            super().close()

    factory = sessionmaker(bind=engine, class_=CloseTrackingSession, expire_on_commit=False)
    sessions = []
    with session_scope(factory) as db:
        sessions.append(db)
        db.add(User(oidc_issuer="issuer", oidc_subject="committed"))
    assert sessions[-1].closed_by_scope

    with pytest.raises(RuntimeError):
        with session_scope(factory) as db:
            sessions.append(db)
            db.add(User(oidc_issuer="issuer", oidc_subject="rolled-back"))
            raise RuntimeError("intentional test failure")
    assert sessions[-1].closed_by_scope
    with ORMSession(engine) as db:
        subjects = set(db.scalars(select(User.oidc_subject)))
    assert subjects == {"committed"}


def test_ai_usage_state_requires_matching_timestamps(engine) -> None:
    with ORMSession(engine) as db:
        user = User(oidc_issuer="issuer", oidc_subject="subject")
        db.add(user)
        db.flush()
        analysis = make_analysis(user.id, status="completed")
        db.add(analysis)
        db.flush()
        now = datetime.now(UTC)
        valid_completed_call = AIUsageCall(
            analysis_id=analysis.id,
            day_utc=now.date(),
            state="completed",
            reserved_cost_usd=Decimal("0.01"),
            actual_cost_usd=Decimal("0.005"),
            model_identifier="gemini-test",
            created_at=now - timedelta(seconds=2),
            call_started_at=now - timedelta(seconds=1),
            finished_at=now,
            retention_expires_at=now + timedelta(days=62),
        )
        db.add(valid_completed_call)
        db.commit()

        invalid_sent_call = AIUsageCall(
            day_utc=now.date(),
            state="sent",
            reserved_cost_usd=Decimal("0.01"),
            model_identifier="gemini-test",
            created_at=now - timedelta(seconds=2),
            retention_expires_at=now + timedelta(days=62),
            finished_at=now,
        )
        db.add(invalid_sent_call)
        with pytest.raises(IntegrityError):
            db.commit()


def test_migration_revision_matches_model_tables_and_constraints() -> None:
    source = MIGRATION_PATH.read_text(encoding="utf-8")
    oidc_source = OIDC_MIGRATION_PATH.read_text(encoding="utf-8")
    auth_retention_source = AUTH_RETENTION_MIGRATION_PATH.read_text(encoding="utf-8")
    migration_tree = ast.parse(source)
    created_tables = {
        node.args[0].value
        for node in ast.walk(migration_tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "create_table"
        and node.args
        and isinstance(node.args[0], ast.Constant)
    }
    assert created_tables == set(Base.metadata.tables) - {"oidc_login_transactions"}
    for constraint in (
        "ck_analyses_lifecycle_timestamps",
        "ck_analyses_source_kind",
        "ck_analyses_ai_status",
        "ck_ai_usage_calls_state_timestamps",
        "ck_ai_usage_calls_started_after_created",
        "ck_ai_usage_calls_finished_after_start",
        "ck_findings_ordinal_limit",
        "ck_suggestions_ordinal_limit",
        "uq_ai_usage_calls_analysis",
    ):
        assert constraint in source
    assert 'revision = "20261112_0001"' in source
    assert "down_revision = None" in source
    oidc_tree = ast.parse(oidc_source)
    oidc_created_tables = {
        node.args[0].value
        for node in ast.walk(oidc_tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "create_table"
        and node.args
        and isinstance(node.args[0], ast.Constant)
    }
    assert oidc_created_tables == {"oidc_login_transactions"}
    for constraint in (
        "ck_oidc_login_transactions_hash_lengths",
        "uq_oidc_login_transactions_state_hash",
        "ck_oidc_login_transactions_expiry",
        "ck_oidc_login_transactions_consumed_after_creation",
    ):
        assert constraint in oidc_source
    assert 'revision = "20261112_0002"' in oidc_source
    assert 'down_revision = "20261112_0001"' in oidc_source
    assert set(Base.metadata.tables) - created_tables == {"oidc_login_transactions"}
    session_indexes = {index.name for index in Session.__table__.indexes}
    assert {"ix_sessions_expires_at", "ix_sessions_revoked_at"} <= session_indexes
    assert 'revision = "20261221_0003"' in auth_retention_source
    assert 'down_revision = "20261112_0002"' in auth_retention_source
    assert '"ix_sessions_expires_at"' in auth_retention_source
    assert '"ix_sessions_revoked_at"' in auth_retention_source
    assert 'postgresql_where=sa.text("revoked_at IS NOT NULL")' in auth_retention_source
