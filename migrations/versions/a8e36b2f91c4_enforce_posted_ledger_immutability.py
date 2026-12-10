"""Enforce append-only posted ledger records in PostgreSQL.

Revision ID: a8e36b2f91c4
Revises: f61b8c2d903e
"""
from typing import Sequence, Union

from alembic import op


revision: str = "a8e36b2f91c4"
down_revision: Union[str, Sequence[str], None] = "f61b8c2d903e"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION paysplit_guard_ledger_transaction_mutation()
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
    """)
    op.execute("""
        CREATE FUNCTION paysplit_guard_ledger_entry_mutation()
        RETURNS trigger AS $$
        DECLARE parent_status text;
        BEGIN
            IF TG_OP = 'UPDATE' AND NEW.transaction_id IS DISTINCT FROM OLD.transaction_id THEN
                RAISE EXCEPTION 'ledger entries cannot be moved between transactions';
            END IF;

            IF TG_OP = 'INSERT' THEN
                SELECT status INTO parent_status
                FROM ledger_transactions WHERE id = NEW.transaction_id FOR UPDATE;
                IF parent_status IS DISTINCT FROM 'draft' THEN
                    RAISE EXCEPTION 'ledger entries can only be added to draft transactions';
                END IF;
                RETURN NEW;
            END IF;

            SELECT status INTO parent_status
            FROM ledger_transactions WHERE id = OLD.transaction_id FOR UPDATE;
            IF parent_status IS DISTINCT FROM 'draft' THEN
                RAISE EXCEPTION 'posted ledger entries are immutable';
            END IF;
            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER trg_ledger_transactions_immutable
        BEFORE INSERT OR UPDATE OR DELETE ON ledger_transactions
        FOR EACH ROW EXECUTE FUNCTION paysplit_guard_ledger_transaction_mutation()
    """)
    op.execute("""
        CREATE TRIGGER trg_ledger_entries_immutable
        BEFORE INSERT OR UPDATE OR DELETE ON ledger_entries
        FOR EACH ROW EXECUTE FUNCTION paysplit_guard_ledger_entry_mutation()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_ledger_entries_immutable ON ledger_entries")
    op.execute("DROP TRIGGER IF EXISTS trg_ledger_transactions_immutable ON ledger_transactions")
    op.execute("DROP FUNCTION IF EXISTS paysplit_guard_ledger_entry_mutation()")
    op.execute("DROP FUNCTION IF EXISTS paysplit_guard_ledger_transaction_mutation()")
