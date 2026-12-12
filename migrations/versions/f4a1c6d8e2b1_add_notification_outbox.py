"""Add durable notification delivery outbox.

Revision ID: f4a1c6d8e2b1
Revises: f3c2b6e9a104
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f4a1c6d8e2b1"
down_revision: Union[str, Sequence[str], None] = "f3c2b6e9a104"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "notification_outbox",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("recipient_email", sa.String(length=320), nullable=False),
        sa.Column("notification_type", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default="pending",
            nullable=False,
        ),
        sa.Column(
            "attempt_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "max_attempts",
            sa.Integer(),
            server_default=sa.text("5"),
            nullable=False,
        ),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("claim_token", sa.Uuid(), nullable=True),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_category", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "notification_type IN ("
            "'salary_received', 'salary_allocation_completed', "
            "'wallet_allocation_completed', 'beneficiary_transfer_succeeded', "
            "'beneficiary_transfer_failed', 'beneficiary_transfer_processing', "
            "'beneficiary_transfer_uncertain')",
            name="ck_notification_outbox_type",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'sending', 'sent', 'failed')",
            name="ck_notification_outbox_status",
        ),
        sa.CheckConstraint(
            "attempt_count >= 0 AND max_attempts > 0 AND attempt_count <= max_attempts",
            name="ck_notification_outbox_attempts",
        ),
        sa.CheckConstraint(
            "status != 'failed' OR attempt_count = max_attempts",
            name="ck_notification_outbox_failed_exhausted",
        ),
        sa.CheckConstraint(
            "(status = 'sending' AND claim_token IS NOT NULL "
            "AND claimed_at IS NOT NULL AND claim_expires_at IS NOT NULL) "
            "OR (status != 'sending' AND claim_token IS NULL "
            "AND claimed_at IS NULL AND claim_expires_at IS NULL)",
            name="ck_notification_outbox_claim_state",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "idempotency_key",
            name="uq_notification_outbox_idempotency_key",
        ),
    )
    op.create_index(
        "ix_notification_outbox_status_next_attempt",
        "notification_outbox",
        ["status", "next_attempt_at"],
        unique=False,
    )
    op.create_index(
        "ix_notification_outbox_status_claim_expiry",
        "notification_outbox",
        ["status", "claim_expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_notification_outbox_user_created",
        "notification_outbox",
        ["user_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_notification_outbox_user_created",
        table_name="notification_outbox",
    )
    op.drop_index(
        "ix_notification_outbox_status_claim_expiry",
        table_name="notification_outbox",
    )
    op.drop_index(
        "ix_notification_outbox_status_next_attempt",
        table_name="notification_outbox",
    )
    op.drop_table("notification_outbox")
