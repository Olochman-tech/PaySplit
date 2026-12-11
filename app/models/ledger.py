import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Uuid,
    UniqueConstraint,
    DDL,
    event,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class LedgerAccount(Base):
    __tablename__ = "ledger_accounts"

    __table_args__ = (
        CheckConstraint(
            "normal_balance IN ('debit', 'credit')",
            name="ck_ledger_account_normal_balance",
        ),
        CheckConstraint(
            "account_type IN ('collection_asset', 'wallet_liability', "
            "'unallocated_liability', 'beneficiary_payable', 'platform_asset')",
            name="ck_ledger_account_type",
        ),
        CheckConstraint(
            "(account_type IN ('collection_asset', 'unallocated_liability') "
            "AND user_id IS NOT NULL AND wallet_id IS NULL AND beneficiary_id IS NULL) OR "
            "(account_type = 'wallet_liability' AND wallet_id IS NOT NULL "
            "AND beneficiary_id IS NULL AND user_id IS NOT NULL) OR "
            "(account_type = 'beneficiary_payable' AND beneficiary_id IS NOT NULL "
            "AND wallet_id IS NULL AND user_id IS NOT NULL) OR "
            "(account_type = 'platform_asset' AND user_id IS NULL "
            "AND wallet_id IS NULL AND beneficiary_id IS NULL)",
            name="ck_ledger_account_destination_type",
        ),
        CheckConstraint(
            "wallet_id IS NULL OR beneficiary_id IS NULL",
            name="ck_ledger_account_single_destination",
        ),
        UniqueConstraint("wallet_id", name="uq_ledger_account_wallet"),
        UniqueConstraint("beneficiary_id", name="uq_ledger_account_beneficiary"),
        Index(
            "uq_ledger_user_account_type",
            "user_id",
            "account_type",
            unique=True,
            postgresql_where=text(
                "user_id IS NOT NULL AND wallet_id IS NULL AND beneficiary_id IS NULL"
            ),
            sqlite_where=text(
                "user_id IS NOT NULL AND wallet_id IS NULL AND beneficiary_id IS NULL"
            ),
        ),
        Index("ix_ledger_accounts_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )

    wallet_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("wallets.id", ondelete="RESTRICT"),
        nullable=True,
    )

    beneficiary_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("beneficiaries.id", ondelete="RESTRICT"),
        nullable=True,
    )

    account_type: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
    )

    name: Mapped[str] = mapped_column(
        String(120),
        nullable=False,
    )

    normal_balance: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
    )

    currency: Mapped[str] = mapped_column(
        String(3),
        nullable=False,
        default="NGN",
    )

    is_active: Mapped[bool] = mapped_column(
        default=True,
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class LedgerTransaction(Base):
    __tablename__ = "ledger_transactions"

    __table_args__ = (
        CheckConstraint(
            "status IN ('draft', 'posted', 'reversed')",
            name="ck_ledger_transaction_status",
        ),
        UniqueConstraint(
            "reference",
            name="uq_ledger_transaction_reference",
        ),
        UniqueConstraint(
            "idempotency_key",
            name="uq_ledger_transaction_idempotency_key",
        ),
        UniqueConstraint(
            "reversal_of_id",
            name="uq_ledger_transaction_reversal",
        ),
        Index(
            "ix_ledger_transactions_created_at",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )

    reversal_of_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("ledger_transactions.id", ondelete="RESTRICT"),
        nullable=True,
    )

    reference: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    idempotency_key: Mapped[str | None] = mapped_column(
        String(150),
        nullable=True,
    )

    transaction_type: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    description: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="draft",
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    posted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"

    __table_args__ = (
        CheckConstraint(
            "entry_type IN ('debit', 'credit')",
            name="ck_ledger_entry_type",
        ),
        CheckConstraint(
            "amount_kobo > 0",
            name="ck_ledger_entry_positive_amount",
        ),
        Index(
            "ix_ledger_entries_account_id",
            "account_id",
        ),
        Index(
            "ix_ledger_entries_transaction_id",
            "transaction_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    transaction_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("ledger_transactions.id", ondelete="RESTRICT"),
        nullable=False,
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("ledger_accounts.id", ondelete="RESTRICT"),
        nullable=False,
    )

    entry_type: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
    )

    amount_kobo: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
    )

    currency: Mapped[str] = mapped_column(
        String(3),
        nullable=False,
        default="NGN",
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


# SQLite test and local metadata-created schemas enforce the same posted-ledger
# protections as PostgreSQL migrations. Reversal validation compares grouped
# entry counts in both directions so repeated, identical journal lines cannot
# be lost through set-based comparison.
event.listen(
    LedgerTransaction.__table__,
    "after_create",
    DDL("""
    CREATE TRIGGER trg_ledger_transactions_insert_draft_only
    BEFORE INSERT ON ledger_transactions
    WHEN NEW.status != 'draft'
    BEGIN
        SELECT RAISE(ABORT, 'ledger transactions must be inserted as draft');
    END
    """).execute_if(dialect="sqlite"),
)
event.listen(
    LedgerEntry.__table__,
    "after_create",
    DDL("""
    CREATE TRIGGER trg_ledger_transactions_posted_immutable_update
    BEFORE UPDATE ON ledger_transactions
    WHEN OLD.status IN ('posted', 'reversed') AND NOT (
        OLD.status = 'posted'
        AND NEW.status = 'reversed'
        AND OLD.id IS NEW.id
        AND OLD.user_id IS NEW.user_id
        AND OLD.reversal_of_id IS NEW.reversal_of_id
        AND OLD.reference IS NEW.reference
        AND OLD.idempotency_key IS NEW.idempotency_key
        AND OLD.transaction_type IS NEW.transaction_type
        AND OLD.description IS NEW.description
        AND OLD.created_at IS NEW.created_at
        AND OLD.posted_at IS NEW.posted_at
        AND EXISTS (
            SELECT 1
            FROM ledger_transactions AS reversal
            WHERE reversal.reversal_of_id = OLD.id
              AND reversal.status = 'posted'
              AND reversal.transaction_type = 'reversal'
              AND reversal.user_id IS OLD.user_id
              AND reversal.posted_at IS NOT NULL
              AND (SELECT COUNT(*) FROM ledger_entries
                   WHERE transaction_id = OLD.id) >= 2
              AND NOT EXISTS (
                  SELECT account_id,
                         CASE entry_type WHEN 'debit' THEN 'credit' ELSE 'debit' END,
                         amount_kobo, currency, COUNT(*)
                  FROM ledger_entries
                  WHERE transaction_id = OLD.id
                  GROUP BY account_id,
                           CASE entry_type WHEN 'debit' THEN 'credit' ELSE 'debit' END,
                           amount_kobo, currency
                  EXCEPT
                  SELECT account_id, entry_type, amount_kobo, currency, COUNT(*)
                  FROM ledger_entries
                  WHERE transaction_id = reversal.id
                  GROUP BY account_id, entry_type, amount_kobo, currency
              )
              AND NOT EXISTS (
                  SELECT account_id, entry_type, amount_kobo, currency, COUNT(*)
                  FROM ledger_entries
                  WHERE transaction_id = reversal.id
                  GROUP BY account_id, entry_type, amount_kobo, currency
                  EXCEPT
                  SELECT account_id,
                         CASE entry_type WHEN 'debit' THEN 'credit' ELSE 'debit' END,
                         amount_kobo, currency, COUNT(*)
                  FROM ledger_entries
                  WHERE transaction_id = OLD.id
                  GROUP BY account_id,
                           CASE entry_type WHEN 'debit' THEN 'credit' ELSE 'debit' END,
                           amount_kobo, currency
              )
        )
    )
    BEGIN
        SELECT RAISE(ABORT, 'posted ledger transaction is immutable or lacks a valid reversal journal');
    END
    """).execute_if(dialect="sqlite"),
)
event.listen(
    LedgerEntry.__table__,
    "after_create",
    DDL("""
    CREATE TRIGGER trg_ledger_transactions_posted_immutable_delete
    BEFORE DELETE ON ledger_transactions
    WHEN OLD.status IN ('posted', 'reversed')
    BEGIN
        SELECT RAISE(ABORT, 'posted ledger transaction cannot be deleted');
    END
    """).execute_if(dialect="sqlite"),
)
event.listen(
    LedgerEntry.__table__,
    "after_create",
    DDL("""
    CREATE TRIGGER trg_ledger_entries_insert_only_draft
    BEFORE INSERT ON ledger_entries
    WHEN COALESCE((SELECT status FROM ledger_transactions WHERE id = NEW.transaction_id), '') != 'draft'
    BEGIN
        SELECT RAISE(ABORT, 'ledger entries can only be added to draft transactions');
    END
    """).execute_if(dialect="sqlite"),
)
event.listen(
    LedgerEntry.__table__,
    "after_create",
    DDL("""
    CREATE TRIGGER trg_ledger_entries_update_only_draft
    BEFORE UPDATE ON ledger_entries
    WHEN NEW.transaction_id IS NOT OLD.transaction_id
      OR COALESCE((SELECT status FROM ledger_transactions WHERE id = OLD.transaction_id), '') != 'draft'
      OR COALESCE((SELECT status FROM ledger_transactions WHERE id = NEW.transaction_id), '') != 'draft'
    BEGIN
        SELECT RAISE(ABORT, 'posted ledger entries are immutable');
    END
    """).execute_if(dialect="sqlite"),
)
event.listen(
    LedgerEntry.__table__,
    "after_create",
    DDL("""
    CREATE TRIGGER trg_ledger_entries_delete_only_draft
    BEFORE DELETE ON ledger_entries
    WHEN COALESCE((SELECT status FROM ledger_transactions WHERE id = OLD.transaction_id), '') != 'draft'
    BEGIN
        SELECT RAISE(ABORT, 'posted ledger entries cannot be deleted');
    END
    """).execute_if(dialect="sqlite"),
)
