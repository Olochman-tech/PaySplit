"""Require owners for user accounts and global scope for platform accounts.

Revision ID: c2a68f14b903
Revises: b3d9f20a761c
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c2a68f14b903"
down_revision: Union[str, Sequence[str], None] = "b3d9f20a761c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_CURRENT_SHAPE = (
    "(account_type IN ('collection_asset', 'unallocated_liability') "
    "AND user_id IS NOT NULL AND wallet_id IS NULL AND beneficiary_id IS NULL) OR "
    "(account_type = 'wallet_liability' AND wallet_id IS NOT NULL "
    "AND beneficiary_id IS NULL AND user_id IS NOT NULL) OR "
    "(account_type = 'beneficiary_payable' AND beneficiary_id IS NOT NULL "
    "AND wallet_id IS NULL AND user_id IS NOT NULL) OR "
    "(account_type = 'platform_asset' AND user_id IS NULL "
    "AND wallet_id IS NULL AND beneficiary_id IS NULL)"
)

_PREVIOUS_SHAPE = (
    "(account_type = 'wallet_liability' AND wallet_id IS NOT NULL "
    "AND beneficiary_id IS NULL AND user_id IS NOT NULL) OR "
    "(account_type = 'beneficiary_payable' AND beneficiary_id IS NOT NULL "
    "AND wallet_id IS NULL AND user_id IS NOT NULL) OR "
    "(account_type NOT IN ('wallet_liability', 'beneficiary_payable') "
    "AND wallet_id IS NULL AND beneficiary_id IS NULL)"
)


def _assert_existing_shapes_are_valid(connection) -> None:
    rows = connection.execute(sa.text(
        f"""
        SELECT id, user_id, account_type, wallet_id, beneficiary_id
        FROM ledger_accounts
        WHERE NOT ({_CURRENT_SHAPE})
        ORDER BY id
        LIMIT 20
        """
    )).fetchall()
    if rows:
        examples = "; ".join(
            f"id={row.id}, user_id={row.user_id}, account_type={row.account_type}, "
            f"wallet_id={row.wallet_id}, beneficiary_id={row.beneficiary_id}"
            for row in rows
        )
        raise RuntimeError(
            "Cannot tighten ledger account destination ownership: existing rows "
            "violate the required account shape. No rows or ledger entries were "
            f"changed. Correct the records through an explicitly reviewed process. Examples: {examples}"
        )

    _assert_destination_owners_are_valid(connection)


def _assert_destination_owners_are_valid(connection) -> None:
    counts = connection.execute(sa.text(
        """
        SELECT 'wallet' AS destination_type, COUNT(*) AS record_count
        FROM ledger_accounts AS account
        LEFT JOIN wallets AS destination ON destination.id = account.wallet_id
        WHERE account.wallet_id IS NOT NULL
          AND (destination.id IS NULL OR destination.user_id IS NULL
               OR account.user_id IS NULL OR destination.user_id <> account.user_id)
        UNION ALL
        SELECT 'beneficiary' AS destination_type, COUNT(*) AS record_count
        FROM ledger_accounts AS account
        LEFT JOIN beneficiaries AS destination ON destination.id = account.beneficiary_id
        WHERE account.beneficiary_id IS NOT NULL
          AND (destination.id IS NULL OR destination.user_id IS NULL
               OR account.user_id IS NULL OR destination.user_id <> account.user_id)
        """
    )).fetchall()
    inconsistencies = [row for row in counts if row.record_count]
    if inconsistencies:
        details = "; ".join(
            f"{row.destination_type} destination mismatch or missing reference: "
            f"{row.record_count} ledger account(s)"
            for row in inconsistencies
        )
        raise RuntimeError(
            "Cannot tighten ledger account destination ownership: "
            f"{details}. Correct the relationships through an explicitly reviewed "
            "process; no financial records were changed."
        )


def upgrade() -> None:
    connection = op.get_bind()
    _assert_existing_shapes_are_valid(connection)

    op.drop_constraint(
        "ck_ledger_account_destination_type", "ledger_accounts", type_="check"
    )
    op.create_check_constraint(
        "ck_ledger_account_destination_type",
        "ledger_accounts",
        _CURRENT_SHAPE,
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_ledger_account_destination_type", "ledger_accounts", type_="check"
    )
    op.create_check_constraint(
        "ck_ledger_account_destination_type",
        "ledger_accounts",
        _PREVIOUS_SHAPE,
    )
