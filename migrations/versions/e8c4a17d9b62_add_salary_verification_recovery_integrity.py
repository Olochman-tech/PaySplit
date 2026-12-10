"""Persist verified pay-ins and enforce allocation receipt ownership.

Revision ID: e8c4a17d9b62
Revises: d4f7a92c1b63
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e8c4a17d9b62"
down_revision: Union[str, Sequence[str], None] = "d4f7a92c1b63"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "salary_receipts",
        sa.Column("provider_verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_unique_constraint(
        "uq_salary_receipt_id_user",
        "salary_receipts",
        ["id", "user_id"],
    )
    op.create_foreign_key(
        "fk_salary_execution_receipt_user",
        "salary_allocation_executions",
        "salary_receipts",
        ["salary_receipt_id", "user_id"],
        ["id", "user_id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_salary_execution_receipt_user",
        "salary_allocation_executions",
        type_="foreignkey",
    )
    op.drop_constraint(
        "uq_salary_receipt_id_user",
        "salary_receipts",
        type_="unique",
    )
    op.drop_column("salary_receipts", "provider_verified_at")
