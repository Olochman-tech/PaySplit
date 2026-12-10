"""Add durable administrator attribution for salary recovery attempts.

Revision ID: c7a91e54bd20
Revises: e8c4a17d9b62
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c7a91e54bd20"
down_revision: Union[str, Sequence[str], None] = "e8c4a17d9b62"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "salary_receipt_recovery_audits",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("salary_receipt_id", sa.Uuid(), nullable=False),
        sa.Column("admin_user_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("failure_code", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["salary_receipt_id"], ["salary_receipts.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["admin_user_id"], ["users.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('started', 'succeeded', 'failed', 'duplicate')",
            name="ck_salary_recovery_audit_status",
        ),
        sa.CheckConstraint(
            "status != 'failed' OR failure_code IS NOT NULL",
            name="ck_salary_recovery_failed_has_code",
        ),
        sa.CheckConstraint(
            "status = 'started' OR completed_at IS NOT NULL",
            name="ck_salary_recovery_completed_has_timestamp",
        ),
    )
    op.create_index(
        "ix_salary_receipt_recovery_audits_salary_receipt_id",
        "salary_receipt_recovery_audits",
        ["salary_receipt_id"],
    )
    op.create_index(
        "ix_salary_receipt_recovery_audits_admin_user_id",
        "salary_receipt_recovery_audits",
        ["admin_user_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_salary_receipt_recovery_audits_admin_user_id",
        table_name="salary_receipt_recovery_audits",
    )
    op.drop_index(
        "ix_salary_receipt_recovery_audits_salary_receipt_id",
        table_name="salary_receipt_recovery_audits",
    )
    op.drop_table("salary_receipt_recovery_audits")
