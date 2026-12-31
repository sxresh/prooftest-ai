"""SQLAlchemy models for the MVP's owner-scoped analysis history."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy import text as sql_text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Base for application persistence models."""


class User(Base):
    """OIDC identity used as the owner of sessions and analysis attempts."""

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("oidc_issuer", "oidc_subject", name="uq_users_oidc_identity"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    oidc_issuer: Mapped[str] = mapped_column(String(512), nullable=False)
    oidc_subject: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sql_text("CURRENT_TIMESTAMP")
    )

    sessions: Mapped[list[Session]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )
    analyses: Mapped[list[Analysis]] = relationship(
        back_populates="owner", cascade="all, delete-orphan", passive_deletes=True
    )


class Session(Base):
    """Revocable browser session; only token hashes are stored."""

    __tablename__ = "sessions"
    __table_args__ = (
        CheckConstraint("expires_at > created_at", name="ck_sessions_expiry_after_creation"),
        CheckConstraint(
            "length(token_hash) = 32 AND length(csrf_token_hash) = 32",
            name="ck_sessions_sha256_hash_lengths",
        ),
        UniqueConstraint("token_hash", name="uq_sessions_token_hash"),
        Index("ix_sessions_user_expiry", "user_id", "expires_at"),
        Index("ix_sessions_expires_at", "expires_at"),
        Index(
            "ix_sessions_revoked_at",
            "revoked_at",
            postgresql_where=sql_text("revoked_at IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    csrf_token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sql_text("CURRENT_TIMESTAMP")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(back_populates="sessions")


class OIDCLoginTransaction(Base):
    """Short-lived, one-time OIDC authorization transaction; secrets are never stored raw."""

    __tablename__ = "oidc_login_transactions"
    __table_args__ = (
        CheckConstraint(
            "length(state_hash) = 32 AND length(nonce_hash) = 32 "
            "AND length(browser_binding_hash) = 32",
            name="ck_oidc_login_transactions_hash_lengths",
        ),
        CheckConstraint("expires_at > created_at", name="ck_oidc_login_transactions_expiry"),
        CheckConstraint(
            "consumed_at IS NULL OR consumed_at >= created_at",
            name="ck_oidc_login_transactions_consumed_after_creation",
        ),
        UniqueConstraint("state_hash", name="uq_oidc_login_transactions_state_hash"),
        Index("ix_oidc_login_transactions_expiry", "expires_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    state_hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    nonce_hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    browser_binding_hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    pkce_verifier_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sql_text("CURRENT_TIMESTAMP")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Analysis(Base):
    """One accepted analysis attempt, including minimal failed-attempt metadata."""

    __tablename__ = "analyses"
    __table_args__ = (
        CheckConstraint(
            "status IN ('processing', 'completed', 'failed')", name="ck_analyses_status"
        ),
        CheckConstraint("source_kind = 'text'", name="ck_analyses_source_kind"),
        CheckConstraint(
            "(status = 'processing' AND lease_expires_at IS NOT NULL AND finished_at IS NULL "
            "AND retention_expires_at IS NULL) OR "
            "(status = 'completed' AND source_name IS NOT NULL AND lease_expires_at IS NULL "
            "AND finished_at IS NOT NULL AND retention_expires_at IS NOT NULL) OR "
            "(status = 'failed' AND lease_expires_at IS NULL AND finished_at IS NOT NULL "
            "AND retention_expires_at IS NOT NULL)",
            name="ck_analyses_lifecycle_timestamps",
        ),
        CheckConstraint(
            "ruff_status IS NULL OR ruff_status IN "
            "('completed', 'skipped_empty', 'skipped_syntax_error', 'unavailable', 'timed_out', 'failed')",
            name="ck_analyses_ruff_status",
        ),
        CheckConstraint(
            "ai_status IN ('not_requested', 'pending', 'completed', 'unavailable')",
            name="ck_analyses_ai_status",
        ),
        CheckConstraint(
            "(include_ai_explanation AND ai_status <> 'not_requested') OR "
            "(NOT include_ai_explanation AND ai_status = 'not_requested')",
            name="ck_analyses_ai_opt_in_status",
        ),
        CheckConstraint(
            "ai_input_tokens IS NULL OR ai_input_tokens >= 0", name="ck_analyses_ai_input_tokens"
        ),
        CheckConstraint(
            "ai_output_tokens IS NULL OR ai_output_tokens >= 0", name="ck_analyses_ai_output_tokens"
        ),
        CheckConstraint("ai_reserved_cost_usd >= 0", name="ck_analyses_ai_reserved_cost"),
        CheckConstraint(
            "ai_actual_cost_usd IS NULL OR ai_actual_cost_usd >= 0",
            name="ck_analyses_ai_actual_cost",
        ),
        Index("ix_analyses_owner_created", "owner_user_id", "created_at", "id"),
        Index("ix_analyses_retention", "retention_expires_at"),
        Index(
            "uq_analyses_one_processing_per_owner",
            "owner_user_id",
            unique=True,
            postgresql_where=sql_text("status = 'processing'"),
            sqlite_where=sql_text("status = 'processing'"),
        ),
        Index(
            "ix_analyses_ai_user_day",
            "owner_user_id",
            "ai_call_started_at",
            postgresql_where=sql_text("ai_call_started_at IS NOT NULL"),
            sqlite_where=sql_text("ai_call_started_at IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    owner_user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    source_kind: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=sql_text("'text'")
    )
    source_name: Mapped[str | None] = mapped_column(String(512))
    include_ai_explanation: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sql_text("CURRENT_TIMESTAMP")
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retention_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(80))
    ruff_status: Mapped[str | None] = mapped_column(String(32))
    ruff_message: Mapped[str | None] = mapped_column(String(500))
    findings_truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    ai_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="not_requested",
        server_default=sql_text("'not_requested'"),
    )
    ai_code: Mapped[str | None] = mapped_column(String(80))
    ai_call_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ai_model_identifier: Mapped[str | None] = mapped_column(String(120))
    ai_input_tokens: Mapped[int | None] = mapped_column(Integer)
    ai_output_tokens: Mapped[int | None] = mapped_column(Integer)
    ai_reserved_cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(10, 6),
        nullable=False,
        default=Decimal("0"),
        server_default=sql_text("0"),
    )
    ai_actual_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(10, 6))

    @property
    def completed_at(self) -> datetime:
        """Bound legacy mixed-clock completion times without changing stored evidence."""
        if self.finished_at is None:
            raise ValueError("Analysis has no completion time")

        def aware(value: datetime) -> datetime:
            return value.replace(tzinfo=UTC) if value.tzinfo is None else value

        return max(aware(self.created_at), aware(self.finished_at))

    owner: Mapped[User] = relationship(back_populates="analyses")
    findings: Mapped[list[Finding]] = relationship(
        back_populates="analysis",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Finding.ordinal",
    )
    suggestions: Mapped[list[Suggestion]] = relationship(
        back_populates="analysis",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Suggestion.ordinal",
    )
    ai_usage_calls: Mapped[list[AIUsageCall]] = relationship(back_populates="analysis")


class Finding(Base):
    """Deterministic AST/Ruff result; distinct from AI suggestions."""

    __tablename__ = "findings"
    __table_args__ = (
        UniqueConstraint("analysis_id", "ordinal", name="uq_findings_analysis_ordinal"),
        CheckConstraint("ordinal BETWEEN 0 AND 99", name="ck_findings_ordinal_limit"),
        CheckConstraint("category = 'static_analysis'", name="ck_findings_category"),
        CheckConstraint(
            "origin IN ('python_ast', 'ruff', 'analysis_engine')", name="ck_findings_origin"
        ),
        CheckConstraint("severity IN ('info', 'warning', 'error')", name="ck_findings_severity"),
        CheckConstraint("line_number > 0", name="ck_findings_line_positive"),
        CheckConstraint("column_number > 0", name="ck_findings_column_positive"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    analysis_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False
    )
    ordinal: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False, default="static_analysis")
    rule_id: Mapped[str] = mapped_column(String(32), nullable=False)
    origin: Mapped[str] = mapped_column(String(32), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    column_number: Mapped[int] = mapped_column(Integer, nullable=False)

    analysis: Mapped[Analysis] = relationship(back_populates="findings")


class Suggestion(Base):
    """Bounded advisory model suggestion, never represented as a finding."""

    __tablename__ = "suggestions"
    __table_args__ = (
        UniqueConstraint("analysis_id", "ordinal", name="uq_suggestions_analysis_ordinal"),
        CheckConstraint("ordinal BETWEEN 0 AND 9", name="ck_suggestions_ordinal_limit"),
        CheckConstraint("advisory IS TRUE", name="ck_suggestions_advisory"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    analysis_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False
    )
    ordinal: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    text: Mapped[str] = mapped_column(String(2000), nullable=False)
    advisory: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sql_text("true")
    )
    model_identifier: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sql_text("CURRENT_TIMESTAMP")
    )

    analysis: Mapped[Analysis] = relationship(back_populates="suggestions")


class AIUsageCall(Base):
    """Global Gemini call reservation/accounting row retained beyond account deletion."""

    __tablename__ = "ai_usage_calls"
    __table_args__ = (
        CheckConstraint(
            "state IN ('reserved', 'sent', 'completed', 'unknown', 'cancelled_before_send')",
            name="ck_ai_usage_calls_state",
        ),
        CheckConstraint(
            "(state = 'reserved' AND call_started_at IS NULL AND finished_at IS NULL) OR "
            "(state = 'sent' AND call_started_at IS NOT NULL AND finished_at IS NULL) OR "
            "(state IN ('completed', 'unknown') AND call_started_at IS NOT NULL "
            "AND finished_at IS NOT NULL) OR "
            "(state = 'cancelled_before_send' AND call_started_at IS NULL "
            "AND finished_at IS NOT NULL)",
            name="ck_ai_usage_calls_state_timestamps",
        ),
        CheckConstraint(
            "call_started_at IS NULL OR call_started_at >= created_at",
            name="ck_ai_usage_calls_started_after_created",
        ),
        CheckConstraint(
            "finished_at IS NULL OR finished_at >= COALESCE(call_started_at, created_at)",
            name="ck_ai_usage_calls_finished_after_start",
        ),
        CheckConstraint("reserved_cost_usd >= 0", name="ck_ai_usage_calls_reserved_cost"),
        CheckConstraint(
            "actual_cost_usd IS NULL OR actual_cost_usd >= 0", name="ck_ai_usage_calls_actual_cost"
        ),
        CheckConstraint(
            "input_tokens IS NULL OR input_tokens >= 0", name="ck_ai_usage_calls_input_tokens"
        ),
        CheckConstraint(
            "output_tokens IS NULL OR output_tokens >= 0", name="ck_ai_usage_calls_output_tokens"
        ),
        UniqueConstraint("analysis_id", name="uq_ai_usage_calls_analysis"),
        Index("ix_ai_usage_calls_day_state", "day_utc", "state"),
        Index("ix_ai_usage_calls_created", "created_at"),
        Index("ix_ai_usage_calls_retention", "retention_expires_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    analysis_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("analyses.id", ondelete="SET NULL")
    )
    day_utc: Mapped[date] = mapped_column(Date, nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    reserved_cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 6), nullable=False)
    actual_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(10, 6))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    model_identifier: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sql_text("CURRENT_TIMESTAMP")
    )
    call_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retention_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    analysis: Mapped[Analysis | None] = relationship(back_populates="ai_usage_calls")
