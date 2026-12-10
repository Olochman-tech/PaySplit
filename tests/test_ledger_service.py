
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.ledger import LedgerTransaction
from app.models.user import User
from app.models.wallet import Wallet
from app.services.ledger_service import (
    add_ledger_entry,
    create_ledger_transaction,
    get_account_balance,
    get_or_create_user_account,
    get_or_create_wallet_account,
    post_ledger_transaction,
    reverse_ledger_transaction,
)


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    Base.metadata.create_all(bind=engine)

    TestingSession = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
    )

    session = TestingSession()

    yield session

    session.close()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def create_user(db):
    user = User(
        first_name="Test",
        last_name="User",
        email=f"{uuid.uuid4().hex}@example.com",
        password_hash="test-password-hash",
    )

    db.add(user)
    db.flush()

    return user


def test_post_balanced_transaction_and_calculate_balances(db):
    user = create_user(db)

    collection = get_or_create_user_account(
        db, user.id, "collection_asset"
    )
    unallocated = get_or_create_user_account(
        db, user.id, "unallocated_liability"
    )

    transaction = create_ledger_transaction(
        db,
        user.id,
        "salary_received",
        idempotency_key=f"salary-{uuid.uuid4().hex}",
    )

    add_ledger_entry(
        db, transaction.id, collection.id, "debit", 100000
    )
    add_ledger_entry(
        db, transaction.id, unallocated.id, "credit", 100000
    )

    post_ledger_transaction(db, transaction.id)
    db.commit()

    assert transaction.status == "posted"
    assert get_account_balance(db, collection.id) == 100000
    assert get_account_balance(db, unallocated.id) == 100000


def test_unbalanced_transaction_cannot_be_posted(db):
    user = create_user(db)

    collection = get_or_create_user_account(
        db, user.id, "collection_asset"
    )
    unallocated = get_or_create_user_account(
        db, user.id, "unallocated_liability"
    )

    transaction = create_ledger_transaction(
        db, user.id, "salary_received"
    )

    add_ledger_entry(
        db, transaction.id, collection.id, "debit", 100000
    )
    add_ledger_entry(
        db, transaction.id, unallocated.id, "credit", 90000
    )

    with pytest.raises(ValueError, match="must balance"):
        post_ledger_transaction(db, transaction.id)


def test_posted_transaction_cannot_receive_more_entries(db):
    user = create_user(db)

    collection = get_or_create_user_account(
        db, user.id, "collection_asset"
    )
    unallocated = get_or_create_user_account(
        db, user.id, "unallocated_liability"
    )

    transaction = create_ledger_transaction(
        db, user.id, "salary_received"
    )

    add_ledger_entry(
        db, transaction.id, collection.id, "debit", 100000
    )
    add_ledger_entry(
        db, transaction.id, unallocated.id, "credit", 100000
    )

    post_ledger_transaction(db, transaction.id)

    with pytest.raises(ValueError, match="draft transactions"):
        add_ledger_entry(
            db, transaction.id, collection.id, "debit", 1000
        )


def test_user_cannot_use_another_users_ledger_account(db):
    first_user = create_user(db)
    second_user = create_user(db)

    first_account = get_or_create_user_account(
        db, first_user.id, "collection_asset"
    )
    second_account = get_or_create_user_account(
        db, second_user.id, "unallocated_liability"
    )

    transaction = create_ledger_transaction(
        db, first_user.id, "salary_received"
    )

    add_ledger_entry(
        db, transaction.id, first_account.id, "debit", 100000
    )

    with pytest.raises(ValueError, match="does not belong"):
        add_ledger_entry(
            db, transaction.id, second_account.id, "credit", 100000
        )


def test_reversal_creates_new_entries_and_restores_balances(db):
    user = create_user(db)

    collection = get_or_create_user_account(
        db, user.id, "collection_asset"
    )
    unallocated = get_or_create_user_account(
        db, user.id, "unallocated_liability"
    )

    transaction = create_ledger_transaction(
        db,
        user.id,
        "salary_received",
        idempotency_key=f"salary-{uuid.uuid4().hex}",
    )

    add_ledger_entry(
        db, transaction.id, collection.id, "debit", 100000
    )
    add_ledger_entry(
        db, transaction.id, unallocated.id, "credit", 100000
    )

    post_ledger_transaction(db, transaction.id)
    db.commit()

    reversal = reverse_ledger_transaction(db, transaction.id)
    db.commit()

    assert reversal.status == "posted"
    assert reversal.reversal_of_id == transaction.id
    assert transaction.status == "reversed"
    assert get_account_balance(db, collection.id) == 0
    assert get_account_balance(db, unallocated.id) == 0

    repeated_reversal = reverse_ledger_transaction(db, transaction.id)
    assert repeated_reversal.id == reversal.id
    assert db.query(LedgerTransaction).filter(
        LedgerTransaction.reversal_of_id == transaction.id
    ).count() == 1
