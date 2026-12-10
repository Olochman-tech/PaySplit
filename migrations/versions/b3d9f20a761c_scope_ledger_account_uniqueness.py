"""Scope ledger account uniqueness to the account's destination.

Revision ID: b3d9f20a761c
Revises: a8e36b2f91c4
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b3d9f20a761c"
down_revision: Union[str, Sequence[str], None] = "a8e36b2f91c4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_USER_ACCOUNT_PREDICATE = (
    "user_id IS NOT NULL AND wallet_id IS NULL AND beneficiary_id IS NULL"
)


def _duplicate_groups(connection, *, include_destinations: bool):
    destination_filter = "" if include_destinations else (
        "AND wallet_id IS NULL AND beneficiary_id IS NULL"
    )
    return connection.execute(sa.text(
        f"""
        SELECT user_id, account_type, COUNT(*) AS account_count
        FROM ledger_accounts
        WHERE user_id IS NOT NULL {destination_filter}
        GROUP BY user_id, account_type
        HAVING COUNT(*) > 1
        ORDER BY account_count DESC
        """
    )).fetchall()


def _invalid_destination_rows(connection):
    return connection.execute(sa.text(
        """
        SELECT id, user_id, account_type, wallet_id, beneficiary_id
        FROM ledger_accounts
        WHERE
            (account_type = 'wallet_liability' AND
                (wallet_id IS NULL OR beneficiary_id IS NOT NULL OR user_id IS NULL))
            OR (account_type = 'beneficiary_payable' AND
                (beneficiary_id IS NULL OR wallet_id IS NOT NULL OR user_id IS NULL))
            OR (account_type NOT IN ('wallet_liability', 'beneficiary_payable') AND
                (wallet_id IS NOT NULL OR beneficiary_id IS NOT NULL))
        LIMIT 10
        """
    )).fetchall()


def _assert_upgrade_data_is_valid(connection) -> None:
    duplicates = _duplicate_groups(connection, include_destinations=False)
    if duplicates:
        details = "; ".join(
            f"user_id={row.user_id}, account_type={row.account_type}, count={row.account_count}"
            for row in duplicates
        )
        raise RuntimeError(
            "Cannot create partial ledger account uniqueness index: duplicate "
            "user-level accounts exist. No accounts or ledger entries were changed. "
            f"Duplicate groups: {details}"
        )

    invalid_rows = _invalid_destination_rows(connection)
    if invalid_rows:
        ids = ", ".join(str(row.id) for row in invalid_rows)
        raise RuntimeError(
            "Cannot enforce ledger account destination types: existing accounts "
            "have invalid account_type/destination combinations. Reconcile them "
            f"explicitly; no financial records were changed. Sample account IDs: {ids}"
        )


def _assert_old_constraint_can_be_restored(connection) -> None:
    duplicates = _duplicate_groups(connection, include_destinations=True)
    if duplicates:
        details = "; ".join(
            f"user_id={row.user_id}, account_type={row.account_type}, count={row.account_count}"
            for row in duplicates
        )
        raise RuntimeError(
            "Cannot downgrade ledger account uniqueness: the old broad constraint "
            "cannot be restored while a user has multiple accounts of the same type. "
            "The partial index and financial records were left unchanged. "
            f"Duplicate groups: {details}"
        )


def upgrade() -> None:
    connection = op.get_bind()
    _assert_upgrade_data_is_valid(connection)

    # The previous constraint prevented multiple wallet and beneficiary
    # accounts per user, even though these accounts are unique by destination.
    op.drop_constraint(
        "uq_ledger_user_account_type", "ledger_accounts", type_="unique"
    )
    op.create_check_constraint(
        "ck_ledger_account_destination_type",
        "ledger_accounts",
        "(account_type = 'wallet_liability' AND wallet_id IS NOT NULL "
        "AND beneficiary_id IS NULL AND user_id IS NOT NULL) OR "
        "(account_type = 'beneficiary_payable' AND beneficiary_id IS NOT NULL "
        "AND wallet_id IS NULL AND user_id IS NOT NULL) OR "
        "(account_type NOT IN ('wallet_liability', 'beneficiary_payable') "
        "AND wallet_id IS NULL AND beneficiary_id IS NULL)",
    )
    op.create_index(
        "uq_ledger_user_account_type",
        "ledger_accounts",
        ["user_id", "account_type"],
        unique=True,
        postgresql_where=sa.text(_USER_ACCOUNT_PREDICATE),
    )


def downgrade() -> None:
    connection = op.get_bind()
    # Check before touching either the partial index or the check constraint.
    _assert_old_constraint_can_be_restored(connection)

    op.drop_index("uq_ledger_user_account_type", table_name="ledger_accounts")
    op.drop_constraint(
        "ck_ledger_account_destination_type", "ledger_accounts", type_="check"
    )
    op.create_unique_constraint(
        "uq_ledger_user_account_type",
        "ledger_accounts",
        ["user_id", "account_type"],
    )
