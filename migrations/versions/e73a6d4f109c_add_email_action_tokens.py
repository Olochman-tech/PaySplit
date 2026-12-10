"""Add hashed one-time email verification and password reset tokens.

Revision ID: e73a6d4f109c
Revises: c2a68f14b903
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e73a6d4f109c"
down_revision: Union[str, Sequence[str], None] = "c2a68f14b903"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "email_action_tokens",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.String(length=32), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "purpose IN ('email_verification', 'password_reset')",
            name="ck_email_action_token_purpose",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash", name="uq_email_action_token_hash"),
    )
    op.create_index(
        "ix_email_action_tokens_user_purpose_created",
        "email_action_tokens",
        ["user_id", "purpose", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_email_action_tokens_user_purpose_created", table_name="email_action_tokens")
    op.drop_table("email_action_tokens")
