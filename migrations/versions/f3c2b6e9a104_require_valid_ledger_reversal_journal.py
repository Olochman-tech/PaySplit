"""Require a posted matching journal before reversing a ledger transaction.

Revision ID: f3c2b6e9a104
Revises: e73a6d4f109c
"""
from typing import Sequence, Union

from alembic import op


revision: str = "f3c2b6e9a104"
down_revision: Union[str, Sequence[str], None] = "e73a6d4f109c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_UPGRADE_FUNCTION = """
CREATE OR REPLACE FUNCTION paysplit_guard_ledger_transaction_mutation()
RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'draft' THEN
            RAISE EXCEPTION 'ledger transactions must be inserted as draft';
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP = 'DELETE' THEN
        IF OLD.status IN ('posted', 'reversed') THEN
            RAISE EXCEPTION 'posted ledger transactions cannot be deleted';
        END IF;
        RETURN OLD;
    END IF;

    IF OLD.status IN ('posted', 'reversed') THEN
        IF NOT (
            OLD.status = 'posted'
            AND NEW.status = 'reversed'
            AND NEW.id IS NOT DISTINCT FROM OLD.id
            AND NEW.user_id IS NOT DISTINCT FROM OLD.user_id
            AND NEW.reversal_of_id IS NOT DISTINCT FROM OLD.reversal_of_id
            AND NEW.reference IS NOT DISTINCT FROM OLD.reference
            AND NEW.idempotency_key IS NOT DISTINCT FROM OLD.idempotency_key
            AND NEW.transaction_type IS NOT DISTINCT FROM OLD.transaction_type
            AND NEW.description IS NOT DISTINCT FROM OLD.description
            AND NEW.created_at IS NOT DISTINCT FROM OLD.created_at
            AND NEW.posted_at IS NOT DISTINCT FROM OLD.posted_at
        ) THEN
            RAISE EXCEPTION 'posted ledger transaction is immutable';
        END IF;

        IF NOT EXISTS (
            SELECT 1
            FROM ledger_transactions AS reversal
            WHERE reversal.reversal_of_id = OLD.id
              AND reversal.status = 'posted'
              AND reversal.transaction_type = 'reversal'
              AND reversal.user_id IS NOT DISTINCT FROM OLD.user_id
              AND reversal.posted_at IS NOT NULL
              AND (SELECT COUNT(*) FROM ledger_entries
                   WHERE transaction_id = OLD.id) >= 2
              AND NOT EXISTS (
                  WITH expected AS (
                      SELECT account_id,
                             CASE entry_type WHEN 'debit' THEN 'credit' ELSE 'debit' END AS entry_type,
                             amount_kobo, currency, COUNT(*) AS line_count
                      FROM ledger_entries
                      WHERE transaction_id = OLD.id
                      GROUP BY account_id,
                               CASE entry_type WHEN 'debit' THEN 'credit' ELSE 'debit' END,
                               amount_kobo, currency
                  ), actual AS (
                      SELECT account_id, entry_type, amount_kobo, currency,
                             COUNT(*) AS line_count
                      FROM ledger_entries
                      WHERE transaction_id = reversal.id
                      GROUP BY account_id, entry_type, amount_kobo, currency
                  )
                  SELECT 1
                  FROM expected AS e
                  FULL OUTER JOIN actual AS a
                    ON e.account_id = a.account_id
                   AND e.entry_type = a.entry_type
                   AND e.amount_kobo = a.amount_kobo
                   AND e.currency = a.currency
                  WHERE e.line_count IS DISTINCT FROM a.line_count
              )
        ) THEN
            RAISE EXCEPTION 'posted transaction requires a matching posted reversal journal';
        END IF;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql
"""


_PREVIOUS_FUNCTION = """
CREATE OR REPLACE FUNCTION paysplit_guard_ledger_transaction_mutation()
RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'draft' THEN
            RAISE EXCEPTION 'ledger transactions must be inserted as draft';
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP = 'DELETE' THEN
        IF OLD.status IN ('posted', 'reversed') THEN
            RAISE EXCEPTION 'posted ledger transactions cannot be deleted';
        END IF;
        RETURN OLD;
    END IF;

    IF OLD.status IN ('posted', 'reversed') THEN
        IF NOT (
            OLD.status = 'posted'
            AND NEW.status = 'reversed'
            AND NEW.id IS NOT DISTINCT FROM OLD.id
            AND NEW.user_id IS NOT DISTINCT FROM OLD.user_id
            AND NEW.reversal_of_id IS NOT DISTINCT FROM OLD.reversal_of_id
            AND NEW.reference IS NOT DISTINCT FROM OLD.reference
            AND NEW.idempotency_key IS NOT DISTINCT FROM OLD.idempotency_key
            AND NEW.transaction_type IS NOT DISTINCT FROM OLD.transaction_type
            AND NEW.description IS NOT DISTINCT FROM OLD.description
            AND NEW.created_at IS NOT DISTINCT FROM OLD.created_at
            AND NEW.posted_at IS NOT DISTINCT FROM OLD.posted_at
        ) THEN
            RAISE EXCEPTION 'posted ledger transaction is immutable';
        END IF;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql
"""


def upgrade() -> None:
    op.execute(_UPGRADE_FUNCTION)


def downgrade() -> None:
    op.execute(_PREVIOUS_FUNCTION)
