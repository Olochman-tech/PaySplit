
import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.ledger import LedgerAccount, LedgerEntry, LedgerTransaction
from app.models.wallet import Wallet
from app.models.beneficiary import Beneficiary


def get_or_create_user_account(
    db: Session,
    user_id: uuid.UUID,
    account_type: str,
) -> LedgerAccount:
    account_settings = {
        "collection_asset": ("Salary Collection", "debit"),
        "unallocated_liability": ("Unallocated Salary", "credit"),
    }

    if account_type not in account_settings:
        raise ValueError("Unsupported user account type.")

    account = db.scalar(
        select(LedgerAccount).where(
            LedgerAccount.user_id == user_id,
            LedgerAccount.account_type == account_type,
        )
    )

    if account:
        if account.wallet_id is not None or account.beneficiary_id is not None:
            raise ValueError("User-level ledger account has an invalid destination.")
        return account

    name, normal_balance = account_settings[account_type]

    account = LedgerAccount(
        user_id=user_id,
        account_type=account_type,
        name=name,
        normal_balance=normal_balance,
        currency="NGN",
    )

    db.add(account)
    db.flush()

    return account


def get_or_create_wallet_account(
    db: Session,
    user_id: uuid.UUID,
    wallet_id: uuid.UUID,
) -> LedgerAccount:
    wallet = db.scalar(
        select(Wallet).where(
            Wallet.id == wallet_id,
            Wallet.user_id == user_id,
        )
    )

    if not wallet:
        raise ValueError("Wallet does not belong to this user.")

    account = db.scalar(
        select(LedgerAccount).where(
            LedgerAccount.wallet_id == wallet_id
        )
    )

    if account:
        if (
            account.user_id != user_id
            or account.account_type != "wallet_liability"
            or account.wallet_id != wallet_id
            or account.beneficiary_id is not None
        ):
            raise ValueError("Wallet account ownership mismatch.")
        return account

    account = LedgerAccount(
        user_id=user_id,
        wallet_id=wallet_id,
        account_type="wallet_liability",
        name=wallet.name,
        normal_balance="credit",
        currency="NGN",
    )

    db.add(account)
    db.flush()

    return account


def get_or_create_beneficiary_account(
    db: Session,
    user_id: uuid.UUID,
    beneficiary_id: uuid.UUID,
) -> LedgerAccount:
    beneficiary = db.scalar(
        select(Beneficiary).where(
            Beneficiary.id == beneficiary_id,
            Beneficiary.user_id == user_id,
        )
    )

    if not beneficiary:
        raise ValueError("Beneficiary does not belong to this user.")

    account = db.scalar(
        select(LedgerAccount).where(
            LedgerAccount.beneficiary_id == beneficiary_id
        )
    )

    if account:
        if (
            account.user_id != user_id
            or account.account_type != "beneficiary_payable"
            or account.beneficiary_id != beneficiary_id
            or account.wallet_id is not None
        ):
            raise ValueError("Beneficiary account ownership mismatch.")
        return account

    account = LedgerAccount(
        user_id=user_id,
        beneficiary_id=beneficiary_id,
        account_type="beneficiary_payable",
        name=beneficiary.name,
        normal_balance="credit",
        currency="NGN",
    )

    db.add(account)
    db.flush()

    return account


def create_ledger_transaction(
    db: Session,
    user_id: uuid.UUID | None,
    transaction_type: str,
    description: str | None = None,
    idempotency_key: str | None = None,
) -> LedgerTransaction:
    if idempotency_key:
        existing = db.scalar(
            select(LedgerTransaction).where(
                LedgerTransaction.idempotency_key == idempotency_key
            )
        )

        if existing:
            if (
                existing.user_id != user_id
                or existing.transaction_type != transaction_type
            ):
                raise ValueError("Idempotency key has already been used.")

            return existing

    transaction = LedgerTransaction(
        user_id=user_id,
        reference=f"LED-{uuid.uuid4().hex}",
        idempotency_key=idempotency_key,
        transaction_type=transaction_type,
        description=description,
        status="draft",
    )

    db.add(transaction)
    db.flush()

    return transaction


def add_ledger_entry(
    db: Session,
    transaction_id: uuid.UUID,
    account_id: uuid.UUID,
    entry_type: str,
    amount_kobo: int,
    currency: str = "NGN",
) -> LedgerEntry:
    transaction = db.scalar(
        select(LedgerTransaction)
        .where(LedgerTransaction.id == transaction_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )

    if not transaction or transaction.status != "draft":
        raise ValueError("Entries can only be added to draft transactions.")

    if entry_type not in ("debit", "credit"):
        raise ValueError("Entry type must be debit or credit.")

    if not isinstance(amount_kobo, int) or isinstance(amount_kobo, bool):
        raise ValueError("Amount must be an integer number of kobo.")

    if amount_kobo <= 0:
        raise ValueError("Amount must be greater than zero.")

    account = db.get(LedgerAccount, account_id)

    if not account or not account.is_active:
        raise ValueError("Ledger account does not exist or is inactive.")

    if account.user_id is not None and account.user_id != transaction.user_id:
        raise ValueError("Ledger account does not belong to this transaction.")

    if account.currency != currency:
        raise ValueError("Entry currency does not match account currency.")

    entry = LedgerEntry(
        transaction_id=transaction_id,
        account_id=account_id,
        entry_type=entry_type,
        amount_kobo=amount_kobo,
        currency=currency,
    )

    db.add(entry)
    db.flush()

    return entry


def post_ledger_transaction(
    db: Session,
    transaction_id: uuid.UUID,
) -> LedgerTransaction:
    transaction = db.scalar(
        select(LedgerTransaction)
        .where(LedgerTransaction.id == transaction_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )

    if not transaction:
        raise ValueError("Transaction not found.")

    if transaction.status != "draft":
        raise ValueError("Only draft transactions can be posted.")

    entries = db.scalars(
        select(LedgerEntry).where(
            LedgerEntry.transaction_id == transaction_id
        )
    ).all()

    if len(entries) < 2:
        raise ValueError("A transaction requires at least two entries.")

    totals = {}

    for entry in entries:
        account = db.get(LedgerAccount, entry.account_id)

        if not account or not account.is_active:
            raise ValueError("A ledger account is missing or inactive.")

        if entry.currency != account.currency:
            raise ValueError("Entry and account currencies do not match.")

        if account.user_id is not None and account.user_id != transaction.user_id:
            raise ValueError("Transaction contains an account owned by another user.")

        totals.setdefault(entry.currency, {"debit": 0, "credit": 0})
        totals[entry.currency][entry.entry_type] += entry.amount_kobo

    for currency_totals in totals.values():
        if currency_totals["debit"] != currency_totals["credit"]:
            raise ValueError("Transaction debits and credits must balance.")

    transaction.status = "posted"
    transaction.posted_at = datetime.now(timezone.utc)

    db.flush()

    return transaction


def get_account_balance(
    db: Session,
    account_id: uuid.UUID,
) -> int:
    account = db.get(LedgerAccount, account_id)

    if not account:
        raise ValueError("Ledger account not found.")

    debit_total = db.scalar(
        select(func.coalesce(func.sum(LedgerEntry.amount_kobo), 0))
        .join(
            LedgerTransaction,
            LedgerTransaction.id == LedgerEntry.transaction_id,
        )
        .where(
            LedgerEntry.account_id == account_id,
            LedgerEntry.entry_type == "debit",
            LedgerTransaction.status.in_(["posted", "reversed"]),
        )
    )

    credit_total = db.scalar(
        select(func.coalesce(func.sum(LedgerEntry.amount_kobo), 0))
        .join(
            LedgerTransaction,
            LedgerTransaction.id == LedgerEntry.transaction_id,
        )
        .where(
            LedgerEntry.account_id == account_id,
            LedgerEntry.entry_type == "credit",
            LedgerTransaction.status.in_(["posted", "reversed"]),
        )
    )

    if account.normal_balance == "debit":
        return int(debit_total - credit_total)

    return int(credit_total - debit_total)


def reverse_ledger_transaction(
    db: Session,
    transaction_id: uuid.UUID,
    description: str | None = None,
) -> LedgerTransaction:
    original = db.scalar(
        select(LedgerTransaction)
        .where(LedgerTransaction.id == transaction_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )

    if not original:
        raise ValueError("Transaction not found.")

    existing_reversal = db.scalar(
        select(LedgerTransaction)
        .where(LedgerTransaction.reversal_of_id == transaction_id)
        .with_for_update()
    )

    if existing_reversal is not None:
        if original.status == "reversed" and existing_reversal.status == "posted":
            return existing_reversal
        raise ValueError("An inconsistent reversal record already exists.")

    if original.status == "reversed":
        raise ValueError("Reversed transaction has no posted reversal record.")

    if original.status != "posted":
        raise ValueError("Only posted transactions can be reversed.")

    original_entries = db.scalars(
        select(LedgerEntry).where(
            LedgerEntry.transaction_id == transaction_id
        )
    ).all()

    reversal = LedgerTransaction(
        user_id=original.user_id,
        reversal_of_id=original.id,
        reference=f"REV-{uuid.uuid4().hex}",
        transaction_type="reversal",
        description=description or f"Reversal of {original.reference}",
        status="draft",
    )

    db.add(reversal)
    db.flush()

    for entry in original_entries:
        add_ledger_entry(
            db=db,
            transaction_id=reversal.id,
            account_id=entry.account_id,
            entry_type="credit" if entry.entry_type == "debit" else "debit",
            amount_kobo=entry.amount_kobo,
            currency=entry.currency,
        )

    post_ledger_transaction(db, reversal.id)

    original.status = "reversed"
    db.flush()

    return reversal
