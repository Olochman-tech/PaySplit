from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy import func
from app.models.ledger import LedgerAccount, LedgerEntry, LedgerTransaction
from app.services.ledger_service import get_account_balance

from app.models.wallet import Wallet
from app.schemas.wallet import WalletCreate


def create_wallet(
    db: Session,
    user_id,
    wallet_data: WalletCreate
) -> Wallet:

    wallet = Wallet(
        user_id=user_id,
        name=wallet_data.name.strip(),
        category=wallet_data.category.value,
        description=wallet_data.description,
        target_kobo=wallet_data.target_kobo
    )

    db.add(wallet)
    db.commit()
    db.refresh(wallet)

    return wallet


def get_user_wallets(
    db: Session,
    user_id
) -> list[Wallet]:

    return list(
        db.scalars(
            select(Wallet)
            .where(Wallet.user_id == user_id)
            .order_by(Wallet.created_at.desc())
        ).all()
    )


def get_wallet_balance(db: Session, user_id, wallet_id):
    wallet = db.scalar(select(Wallet).where(Wallet.id == wallet_id, Wallet.user_id == user_id))
    if wallet is None:
        return None
    account = db.scalar(
        select(LedgerAccount).where(LedgerAccount.wallet_id == wallet.id)
    )
    if account is not None and (
        account.user_id != user_id or account.account_type != "wallet_liability"
    ):
        return None
    balance = get_account_balance(db, account.id) if account is not None else 0
    return {
        "wallet_id": wallet.id,
        "balance_kobo": balance,
        "target_kobo": wallet.target_kobo,
        "remaining_to_target_kobo": (
            max(0, wallet.target_kobo - balance) if wallet.target_kobo is not None else None
        ),
    }


def get_wallet_transactions(
    db: Session, user_id, wallet_id, *, limit=50, offset=0,
    transaction_type=None, start_at=None, end_at=None,
):
    wallet = db.scalar(select(Wallet).where(Wallet.id == wallet_id, Wallet.user_id == user_id))
    if wallet is None:
        return None
    account = db.scalar(
        select(LedgerAccount).where(LedgerAccount.wallet_id == wallet.id)
    )
    if account is not None and (
        account.user_id != user_id or account.account_type != "wallet_liability"
    ):
        return None
    if account is None:
        return [], 0

    statement = (
        select(LedgerEntry, LedgerTransaction)
        .join(LedgerTransaction, LedgerTransaction.id == LedgerEntry.transaction_id)
        .where(
            LedgerEntry.account_id == account.id,
            LedgerTransaction.status.in_(("posted", "reversed")),
        )
    )
    if transaction_type:
        statement = statement.where(LedgerTransaction.transaction_type == transaction_type)
    if start_at:
        statement = statement.where(LedgerTransaction.created_at >= start_at)
    if end_at:
        statement = statement.where(LedgerTransaction.created_at <= end_at)
    total = int(db.scalar(select(func.count()).select_from(statement.subquery())) or 0)
    rows = db.execute(
        statement.order_by(LedgerTransaction.created_at.desc(), LedgerTransaction.id.desc())
        .limit(limit).offset(offset)
    ).all()
    items = [
        {
            "transaction_id": transaction.id,
            "reference": transaction.reference,
            "transaction_type": transaction.transaction_type,
            "status": transaction.status,
            "direction": entry.entry_type,
            "amount_kobo": entry.amount_kobo,
            "currency": entry.currency,
            "created_at": transaction.created_at,
        }
        for entry, transaction in rows
    ]
    return items, total


def export_wallet_transactions(
    db: Session, user_id, wallet_id, *, start_at=None, end_at=None, max_rows=10000,
):
    """Return a bounded, owner-scoped ledger statement for one wallet.

    Export deliberately uses the same posted/reversed journal scope as the
    interactive history endpoint and excludes provider and account details.
    """
    wallet = db.scalar(select(Wallet).where(Wallet.id == wallet_id, Wallet.user_id == user_id))
    if wallet is None:
        return None

    account = db.scalar(select(LedgerAccount).where(LedgerAccount.wallet_id == wallet.id))
    if account is not None and (
        account.user_id != user_id or account.account_type != "wallet_liability"
    ):
        return None
    if account is None:
        return []

    statement = (
        select(LedgerEntry, LedgerTransaction)
        .join(LedgerTransaction, LedgerTransaction.id == LedgerEntry.transaction_id)
        .where(
            LedgerEntry.account_id == account.id,
            LedgerTransaction.status.in_(("posted", "reversed")),
        )
    )
    if start_at:
        statement = statement.where(LedgerTransaction.created_at >= start_at)
    if end_at:
        statement = statement.where(LedgerTransaction.created_at <= end_at)

    rows = db.execute(
        statement.order_by(LedgerTransaction.created_at.desc(), LedgerTransaction.id.desc())
        .limit(max_rows + 1)
    ).all()
    if len(rows) > max_rows:
        raise OverflowError("Statement exceeds the export row limit; narrow the date range.")
    return [
        {
            "transaction_id": transaction.id,
            "reference": transaction.reference,
            "transaction_type": transaction.transaction_type,
            "status": transaction.status,
            "direction": entry.entry_type,
            "amount_kobo": entry.amount_kobo,
            "currency": entry.currency,
            "created_at": transaction.created_at,
        }
        for entry, transaction in rows
    ]
