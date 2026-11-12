"""Add short-lived OIDC login transactions.

Revision ID: 20261112_0002
Revises: 20261112_0001
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261112_0002"
down_revision = "20261112_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "oidc_login_transactions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("state_hash", sa.LargeBinary(32), nullable=False),
        sa.Column("nonce_hash", sa.LargeBinary(32), nullable=False),
        sa.Column("browser_binding_hash", sa.LargeBinary(32), nullable=False),
        sa.Column("pkce_verifier_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "length(state_hash) = 32 AND length(nonce_hash) = 32 "
            "AND length(browser_binding_hash) = 32",
            name="ck_oidc_login_transactions_hash_lengths",
        ),
        sa.CheckConstraint("expires_at > created_at", name="ck_oidc_login_transactions_expiry"),
        sa.CheckConstraint(
            "consumed_at IS NULL OR consumed_at >= created_at",
            name="ck_oidc_login_transactions_consumed_after_creation",
        ),
        sa.UniqueConstraint("state_hash", name="uq_oidc_login_transactions_state_hash"),
    )
    op.create_index(
        "ix_oidc_login_transactions_expiry",
        "oidc_login_transactions",
        ["expires_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_oidc_login_transactions_expiry", table_name="oidc_login_transactions")
    op.drop_table("oidc_login_transactions")
