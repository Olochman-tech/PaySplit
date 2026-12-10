"""Add durable salary allocation execution records.

Revision ID: d4f7a92c1b63
Revises: b790def0f11c
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d4f7a92c1b63"
down_revision: Union[str, Sequence[str], None] = "b790def0f11c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _assert_no_duplicate_user_accounts(connection) -> None:
    duplicates = connection.execute(sa.text(
        """
        SELECT user_id, account_type, COUNT(*) AS account_count
        FROM ledger_accounts
        WHERE user_id IS NOT NULL
        GROUP BY user_id, account_type
        HAVING COUNT(*) > 1
        ORDER BY account_count DESC
        """
    )).fetchall()
    if duplicates:
        details = "; ".join(
            f"user_id={row.user_id}, account_type={row.account_type}, count={row.account_count}"
            for row in duplicates
        )
        raise RuntimeError(
            "Cannot add uq_ledger_user_account_type: duplicate user ledger "
            "accounts exist. Review and reconcile these accounts manually, "
            f"then rerun the migration. Duplicate groups: {details}"
        )


def upgrade() -> None:
    _assert_no_duplicate_user_accounts(op.get_bind())
    op.create_unique_constraint(
        "uq_ledger_user_account_type",
        "ledger_accounts",
        ["user_id", "account_type"],
    )
    op.create_table(
        "salary_allocation_executions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("salary_receipt_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("salary_kobo", sa.BigInteger(), nullable=False),
        sa.Column("total_allocated_kobo", sa.BigInteger(), nullable=False),
        sa.Column("remaining_kobo", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["salary_receipt_id"], ["salary_receipts.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("salary_receipt_id", name="uq_allocation_execution_receipt"),
        sa.CheckConstraint("salary_kobo >= 0", name="ck_salary_execution_salary_nonnegative"),
        sa.CheckConstraint("total_allocated_kobo >= 0", name="ck_salary_execution_allocated_nonnegative"),
        sa.CheckConstraint("remaining_kobo >= 0", name="ck_salary_execution_remaining_nonnegative"),
        sa.CheckConstraint(
            "total_allocated_kobo + remaining_kobo = salary_kobo",
            name="ck_salary_execution_balanced_allocation",
        ),
        sa.CheckConstraint("status IN ('ready')", name="ck_salary_execution_status"),
    )
    op.create_index("ix_salary_allocation_executions_user_id", "salary_allocation_executions", ["user_id"])
    op.create_table(
        "salary_allocations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("execution_id", sa.Uuid(), nullable=False),
        sa.Column("split_rule_id", sa.Uuid(), nullable=False),
        sa.Column("destination_type", sa.String(length=20), nullable=False),
        sa.Column("destination_id", sa.Uuid(), nullable=False),
        sa.Column("allocation_type", sa.String(length=20), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("requested_kobo", sa.BigInteger(), nullable=False),
        sa.Column("available_kobo", sa.BigInteger(), nullable=False),
        sa.Column("allocated_kobo", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["execution_id"], ["salary_allocation_executions.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["split_rule_id"], ["split_rules.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("execution_id", "split_rule_id", name="uq_salary_allocation_rule"),
        sa.CheckConstraint("requested_kobo >= 0", name="ck_salary_allocation_requested_nonnegative"),
        sa.CheckConstraint("available_kobo >= 0", name="ck_salary_allocation_available_nonnegative"),
        sa.CheckConstraint("allocated_kobo >= 0", name="ck_salary_allocation_allocated_nonnegative"),
        sa.CheckConstraint("allocated_kobo <= requested_kobo", name="ck_salary_allocation_not_over_requested"),
        sa.CheckConstraint("allocated_kobo <= available_kobo", name="ck_salary_allocation_not_over_available"),
        sa.CheckConstraint(
            "destination_type IN ('wallet', 'beneficiary')",
            name="ck_salary_allocation_destination_type",
        ),
        sa.CheckConstraint(
            "allocation_type IN ('fixed', 'percentage')",
            name="ck_salary_allocation_type",
        ),
        sa.CheckConstraint("status IN ('allocated', 'skipped')", name="ck_salary_allocation_status"),
        sa.CheckConstraint(
            "status != 'skipped' OR allocated_kobo = 0",
            name="ck_salary_allocation_skipped_is_zero",
        ),
        sa.CheckConstraint(
            "status != 'allocated' OR allocated_kobo = requested_kobo",
            name="ck_salary_allocation_allocated_matches_request",
        ),
    )
    op.create_index("ix_salary_allocations_execution_id", "salary_allocations", ["execution_id"])


def downgrade() -> None:
    op.drop_index("ix_salary_allocations_execution_id", table_name="salary_allocations")
    op.drop_table("salary_allocations")
    op.drop_index("ix_salary_allocation_executions_user_id", table_name="salary_allocation_executions")
    op.drop_table("salary_allocation_executions")
    op.drop_constraint("uq_ledger_user_account_type", "ledger_accounts", type_="unique")
