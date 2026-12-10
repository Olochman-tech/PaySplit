"""extend ledger account types and reversals

Revision ID: b790def0f11c
Revises: ca39ef54b788
Create Date: 2026-12-10 13:22:58.733278

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b790def0f11c"
down_revision: Union[str, Sequence[str], None] = "ca39ef54b788"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_constraint(
        "ck_ledger_account_type",
        "ledger_accounts",
        type_="check",
    )

    op.create_check_constraint(
        "ck_ledger_account_type",
        "ledger_accounts",
        "account_type IN ('collection_asset', "
        "'unallocated_liability', 'wallet_liability', "
        "'beneficiary_payable', 'platform_asset')",
    )

    op.add_column(
        "ledger_transactions",
        sa.Column("reversal_of_id", sa.Uuid(), nullable=True),
    )

    op.create_unique_constraint(
        "uq_ledger_transaction_reversal",
        "ledger_transactions",
        ["reversal_of_id"],
    )

    op.create_foreign_key(
        "fk_ledger_transactions_reversal_of_id",
        "ledger_transactions",
        "ledger_transactions",
        ["reversal_of_id"],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_ledger_transactions_reversal_of_id",
        "ledger_transactions",
        type_="foreignkey",
    )

    op.drop_constraint(
        "uq_ledger_transaction_reversal",
        "ledger_transactions",
        type_="unique",
    )

    op.drop_column(
        "ledger_transactions",
        "reversal_of_id",
    )

    op.drop_constraint(
        "ck_ledger_account_type",
        "ledger_accounts",
        type_="check",
    )

    op.create_check_constraint(
        "ck_ledger_account_type",
        "ledger_accounts",
        "account_type IN ('collection_asset', "
        "'wallet_liability', 'beneficiary_payable', "
        "'platform_asset')",
    )
