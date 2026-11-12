"""Create the initial owner-scoped MVP persistence schema.

Revision ID: 20261112_0001
Revises:
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261112_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("oidc_issuer", sa.String(512), nullable=False),
        sa.Column("oidc_subject", sa.String(255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.UniqueConstraint("oidc_issuer", "oidc_subject", name="uq_users_oidc_identity"),
    )
    op.create_table(
        "sessions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(32), nullable=False),
        sa.Column("csrf_token_hash", sa.LargeBinary(32), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("expires_at > created_at", name="ck_sessions_expiry_after_creation"),
        sa.CheckConstraint(
            "length(token_hash) = 32 AND length(csrf_token_hash) = 32",
            name="ck_sessions_sha256_hash_lengths",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("token_hash", name="uq_sessions_token_hash"),
    )
    op.create_index("ix_sessions_user_expiry", "sessions", ["user_id", "expires_at"])
    op.create_table(
        "analyses",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("owner_user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("source_kind", sa.String(16), server_default=sa.text("'text'"), nullable=False),
        sa.Column("source_name", sa.String(512)),
        sa.Column("include_ai_explanation", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("retention_expires_at", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(80)),
        sa.Column("ruff_status", sa.String(32)),
        sa.Column("ruff_message", sa.String(500)),
        sa.Column("findings_truncated", sa.Boolean(), nullable=False),
        sa.Column(
            "ai_status", sa.String(16), server_default=sa.text("'not_requested'"), nullable=False
        ),
        sa.Column("ai_code", sa.String(80)),
        sa.Column("ai_call_started_at", sa.DateTime(timezone=True)),
        sa.Column("ai_model_identifier", sa.String(120)),
        sa.Column("ai_input_tokens", sa.Integer()),
        sa.Column("ai_output_tokens", sa.Integer()),
        sa.Column(
            "ai_reserved_cost_usd", sa.Numeric(10, 6), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("ai_actual_cost_usd", sa.Numeric(10, 6)),
        sa.CheckConstraint(
            "status IN ('processing', 'completed', 'failed')", name="ck_analyses_status"
        ),
        sa.CheckConstraint("source_kind = 'text'", name="ck_analyses_source_kind"),
        sa.CheckConstraint(
            "(status = 'processing' AND lease_expires_at IS NOT NULL AND finished_at IS NULL AND retention_expires_at IS NULL) OR "
            "(status = 'completed' AND source_name IS NOT NULL AND lease_expires_at IS NULL AND finished_at IS NOT NULL AND retention_expires_at IS NOT NULL) OR "
            "(status = 'failed' AND lease_expires_at IS NULL AND finished_at IS NOT NULL AND retention_expires_at IS NOT NULL)",
            name="ck_analyses_lifecycle_timestamps",
        ),
        sa.CheckConstraint(
            "ruff_status IS NULL OR ruff_status IN ('completed', 'skipped_empty', 'skipped_syntax_error', 'unavailable', 'timed_out', 'failed')",
            name="ck_analyses_ruff_status",
        ),
        sa.CheckConstraint(
            "ai_status IN ('not_requested', 'pending', 'completed', 'unavailable')",
            name="ck_analyses_ai_status",
        ),
        sa.CheckConstraint(
            "(include_ai_explanation AND ai_status <> 'not_requested') OR "
            "(NOT include_ai_explanation AND ai_status = 'not_requested')",
            name="ck_analyses_ai_opt_in_status",
        ),
        sa.CheckConstraint(
            "ai_input_tokens IS NULL OR ai_input_tokens >= 0", name="ck_analyses_ai_input_tokens"
        ),
        sa.CheckConstraint(
            "ai_output_tokens IS NULL OR ai_output_tokens >= 0", name="ck_analyses_ai_output_tokens"
        ),
        sa.CheckConstraint("ai_reserved_cost_usd >= 0", name="ck_analyses_ai_reserved_cost"),
        sa.CheckConstraint(
            "ai_actual_cost_usd IS NULL OR ai_actual_cost_usd >= 0",
            name="ck_analyses_ai_actual_cost",
        ),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_analyses_owner_created", "analyses", ["owner_user_id", "created_at", "id"])
    op.create_index("ix_analyses_retention", "analyses", ["retention_expires_at"])
    op.create_index(
        "uq_analyses_one_processing_per_owner",
        "analyses",
        ["owner_user_id"],
        unique=True,
        postgresql_where=sa.text("status = 'processing'"),
        sqlite_where=sa.text("status = 'processing'"),
    )
    op.create_index(
        "ix_analyses_ai_user_day",
        "analyses",
        ["owner_user_id", "ai_call_started_at"],
        postgresql_where=sa.text("ai_call_started_at IS NOT NULL"),
        sqlite_where=sa.text("ai_call_started_at IS NOT NULL"),
    )
    op.create_table(
        "findings",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("analysis_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("ordinal", sa.SmallInteger(), nullable=False),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("rule_id", sa.String(32), nullable=False),
        sa.Column("origin", sa.String(32), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("description", sa.String(500), nullable=False),
        sa.Column("line_number", sa.Integer(), nullable=False),
        sa.Column("column_number", sa.Integer(), nullable=False),
        sa.CheckConstraint("ordinal BETWEEN 0 AND 99", name="ck_findings_ordinal_limit"),
        sa.CheckConstraint("category = 'static_analysis'", name="ck_findings_category"),
        sa.CheckConstraint(
            "origin IN ('python_ast', 'ruff', 'analysis_engine')", name="ck_findings_origin"
        ),
        sa.CheckConstraint("severity IN ('info', 'warning', 'error')", name="ck_findings_severity"),
        sa.CheckConstraint("line_number > 0", name="ck_findings_line_positive"),
        sa.CheckConstraint("column_number > 0", name="ck_findings_column_positive"),
        sa.ForeignKeyConstraint(["analysis_id"], ["analyses.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("analysis_id", "ordinal", name="uq_findings_analysis_ordinal"),
    )
    op.create_table(
        "suggestions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("analysis_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("ordinal", sa.SmallInteger(), nullable=False),
        sa.Column("text", sa.String(2000), nullable=False),
        sa.Column("advisory", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("model_identifier", sa.String(120), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint("ordinal BETWEEN 0 AND 9", name="ck_suggestions_ordinal_limit"),
        sa.CheckConstraint("advisory IS TRUE", name="ck_suggestions_advisory"),
        sa.ForeignKeyConstraint(["analysis_id"], ["analyses.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("analysis_id", "ordinal", name="uq_suggestions_analysis_ordinal"),
    )
    op.create_table(
        "ai_usage_calls",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("analysis_id", sa.Uuid(as_uuid=True)),
        sa.Column("day_utc", sa.Date(), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("reserved_cost_usd", sa.Numeric(10, 6), nullable=False),
        sa.Column("actual_cost_usd", sa.Numeric(10, 6)),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.Column("model_identifier", sa.String(120), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("call_started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("retention_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "state IN ('reserved', 'sent', 'completed', 'unknown', 'cancelled_before_send')",
            name="ck_ai_usage_calls_state",
        ),
        sa.CheckConstraint(
            "(state = 'reserved' AND call_started_at IS NULL AND finished_at IS NULL) OR "
            "(state = 'sent' AND call_started_at IS NOT NULL AND finished_at IS NULL) OR "
            "(state IN ('completed', 'unknown') AND call_started_at IS NOT NULL AND finished_at IS NOT NULL) OR "
            "(state = 'cancelled_before_send' AND call_started_at IS NULL AND finished_at IS NOT NULL)",
            name="ck_ai_usage_calls_state_timestamps",
        ),
        sa.CheckConstraint(
            "call_started_at IS NULL OR call_started_at >= created_at",
            name="ck_ai_usage_calls_started_after_created",
        ),
        sa.CheckConstraint(
            "finished_at IS NULL OR finished_at >= COALESCE(call_started_at, created_at)",
            name="ck_ai_usage_calls_finished_after_start",
        ),
        sa.CheckConstraint("reserved_cost_usd >= 0", name="ck_ai_usage_calls_reserved_cost"),
        sa.CheckConstraint(
            "actual_cost_usd IS NULL OR actual_cost_usd >= 0", name="ck_ai_usage_calls_actual_cost"
        ),
        sa.CheckConstraint(
            "input_tokens IS NULL OR input_tokens >= 0", name="ck_ai_usage_calls_input_tokens"
        ),
        sa.CheckConstraint(
            "output_tokens IS NULL OR output_tokens >= 0", name="ck_ai_usage_calls_output_tokens"
        ),
        sa.ForeignKeyConstraint(["analysis_id"], ["analyses.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("analysis_id", name="uq_ai_usage_calls_analysis"),
    )
    op.create_index("ix_ai_usage_calls_day_state", "ai_usage_calls", ["day_utc", "state"])
    op.create_index("ix_ai_usage_calls_created", "ai_usage_calls", ["created_at"])
    op.create_index("ix_ai_usage_calls_retention", "ai_usage_calls", ["retention_expires_at"])


def downgrade() -> None:
    op.drop_table("ai_usage_calls")
    op.drop_table("suggestions")
    op.drop_table("findings")
    op.drop_index("ix_analyses_ai_user_day", table_name="analyses")
    op.drop_index("uq_analyses_one_processing_per_owner", table_name="analyses")
    op.drop_index("ix_analyses_retention", table_name="analyses")
    op.drop_index("ix_analyses_owner_created", table_name="analyses")
    op.drop_table("analyses")
    op.drop_index("ix_sessions_user_expiry", table_name="sessions")
    op.drop_table("sessions")
    op.drop_table("users")
