"""Add durable allocation fulfilment and beneficiary transfer lifecycle.

Revision ID: f61b8c2d903e
Revises: c7a91e54bd20
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f61b8c2d903e"
down_revision: Union[str, Sequence[str], None] = "c7a91e54bd20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _assert_no_operational_fulfilment_records(connection) -> None:
    transfer_count = connection.execute(
        sa.text("SELECT COUNT(*) FROM beneficiary_transfers")
    ).scalar_one()
    allocation_count = connection.execute(
        sa.text(
            "SELECT COUNT(*) FROM salary_allocations "
            "WHERE fulfillment_status NOT IN ('pending', 'skipped')"
        )
    ).scalar_one()
    if transfer_count or allocation_count:
        raise RuntimeError(
            "Refusing to downgrade allocation fulfilment: operational transfer or "
            "fulfilment records exist. Archive/reconcile them explicitly before "
            "downgrading; the migration will not delete financial evidence. "
            f"beneficiary_transfers={transfer_count}, completed_allocations={allocation_count}."
        )


def upgrade() -> None:
    op.add_column(
        "salary_allocations",
        sa.Column(
            "fulfillment_status",
            sa.String(length=20),
            server_default="pending",
            nullable=True,
        ),
    )
    op.execute(
        "UPDATE salary_allocations SET fulfillment_status = "
        "CASE WHEN status = 'skipped' THEN 'skipped' ELSE 'pending' END"
    )
    op.alter_column(
        "salary_allocations", "fulfillment_status",
        existing_type=sa.String(length=20),
        server_default=None,
        nullable=False,
    )
    op.create_check_constraint(
        "ck_salary_allocation_fulfillment_status",
        "salary_allocations",
        "fulfillment_status IN ('skipped', 'pending', 'processing', 'success', "
        "'failed', 'uncertain', 'reversed')",
    )
    op.create_check_constraint(
        "ck_salary_allocation_fulfillment_matches_status",
        "salary_allocations",
        "(status = 'skipped' AND fulfillment_status = 'skipped') OR "
        "(status = 'allocated' AND fulfillment_status != 'skipped')",
    )

    op.create_table(
        "beneficiary_transfers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("allocation_id", sa.Uuid(), nullable=False),
        sa.Column("salary_receipt_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("beneficiary_id", sa.Uuid(), nullable=False),
        sa.Column("reference", sa.String(length=100), nullable=False),
        sa.Column("amount_kobo", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("provider_transfer_code", sa.String(length=100), nullable=True),
        sa.Column("provider_transfer_id", sa.String(length=100), nullable=True),
        sa.Column("initiated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["allocation_id"], ["salary_allocations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["salary_receipt_id"], ["salary_receipts.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["beneficiary_id"], ["beneficiaries.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("allocation_id", name="uq_beneficiary_transfer_allocation"),
        sa.UniqueConstraint("reference", name="uq_beneficiary_transfer_reference"),
        sa.UniqueConstraint("provider_transfer_id", name="uq_beneficiary_transfer_provider_id"),
        sa.CheckConstraint("amount_kobo > 0", name="ck_beneficiary_transfer_amount_positive"),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'success', 'failed', 'uncertain', 'reversed')",
            name="ck_beneficiary_transfer_status",
        ),
    )
    op.create_index("ix_beneficiary_transfers_receipt_id", "beneficiary_transfers", ["salary_receipt_id"])
    op.create_index("ix_beneficiary_transfers_user_id", "beneficiary_transfers", ["user_id"])
    op.create_index("ix_beneficiary_transfers_status", "beneficiary_transfers", ["status"])


def downgrade() -> None:
    _assert_no_operational_fulfilment_records(op.get_bind())
    op.drop_index("ix_beneficiary_transfers_status", table_name="beneficiary_transfers")
    op.drop_index("ix_beneficiary_transfers_user_id", table_name="beneficiary_transfers")
    op.drop_index("ix_beneficiary_transfers_receipt_id", table_name="beneficiary_transfers")
    op.drop_table("beneficiary_transfers")
    op.drop_constraint(
        "ck_salary_allocation_fulfillment_matches_status",
        "salary_allocations", type_="check",
    )
    op.drop_constraint(
        "ck_salary_allocation_fulfillment_status",
        "salary_allocations", type_="check",
    )
    op.drop_column("salary_allocations", "fulfillment_status")
