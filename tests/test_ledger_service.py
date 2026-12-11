
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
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


def _posted_salary_journal(db, user, collection, unallocated):
    transaction = create_ledger_transaction(db, user.id, "salary_received")
    add_ledger_entry(db, transaction.id, collection.id, "debit", 100000)
    add_ledger_entry(db, transaction.id, unallocated.id, "credit", 100000)
    post_ledger_transaction(db, transaction.id)
    db.flush()
    return transaction


def test_reversal_relationship_matches_existing_migration(db):
    column = LedgerTransaction.__table__.c.reversal_of_id
    foreign_key = next(iter(column.foreign_keys))
    unique = next(
        constraint
        for constraint in LedgerTransaction.__table__.constraints
        if constraint.name == "uq_ledger_transaction_reversal"
    )

    assert column.nullable is True
    assert foreign_key.target_fullname == "ledger_transactions.id"
    assert foreign_key.ondelete == "RESTRICT"
    assert tuple(column.name for column in unique.columns) == ("reversal_of_id",)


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

    assert reverse_ledger_transaction(db, transaction.id) is reversal


@pytest.mark.parametrize("invalid_case", ["owner", "type", "entries"])
def test_posted_transaction_rejects_invalid_reversal_journal(db, invalid_case):
    user = create_user(db)
    collection = get_or_create_user_account(db, user.id, "collection_asset")
    unallocated = get_or_create_user_account(db, user.id, "unallocated_liability")
    original = _posted_salary_journal(db, user, collection, unallocated)

    reversal_user = create_user(db) if invalid_case == "owner" else user
    if invalid_case == "owner":
        reversal_collection = get_or_create_user_account(
            db, reversal_user.id, "collection_asset"
        )
        reversal_unallocated = get_or_create_user_account(
            db, reversal_user.id, "unallocated_liability"
        )
    else:
        reversal_collection = collection
        reversal_unallocated = unallocated

    reversal = create_ledger_transaction(
        db,
        reversal_user.id,
        "not_a_reversal" if invalid_case == "type" else "reversal",
    )
    reversal.reversal_of_id = original.id
    amount = 99999 if invalid_case == "entries" else 100000
    add_ledger_entry(db, reversal.id, reversal_collection.id, "credit", amount)
    add_ledger_entry(db, reversal.id, reversal_unallocated.id, "debit", amount)
    post_ledger_transaction(db, reversal.id)

    original.status = "reversed"
    with pytest.raises(IntegrityError, match="valid reversal journal"):
        db.flush()


def test_reversal_constraint_prevents_duplicate_reversal_records(db):
    user = create_user(db)
    collection = get_or_create_user_account(db, user.id, "collection_asset")
    unallocated = get_or_create_user_account(db, user.id, "unallocated_liability")
    original = _posted_salary_journal(db, user, collection, unallocated)
    reverse_ledger_transaction(db, original.id)
    db.commit()

    duplicate = create_ledger_transaction(db, user.id, "reversal")
    duplicate.reversal_of_id = original.id
    with pytest.raises(IntegrityError):
        db.flush()


def test_reversal_journal_comparison_preserves_duplicate_entry_counts(db):
    user = create_user(db)
    collection = get_or_create_user_account(db, user.id, "collection_asset")
    unallocated = get_or_create_user_account(db, user.id, "unallocated_liability")
    original = create_ledger_transaction(db, user.id, "salary_received")
    add_ledger_entry(db, original.id, collection.id, "debit", 50000)
    add_ledger_entry(db, original.id, collection.id, "debit", 50000)
    add_ledger_entry(db, original.id, unallocated.id, "credit", 100000)
    post_ledger_transaction(db, original.id)

    reversal = reverse_ledger_transaction(db, original.id)
    db.commit()

    assert reversal.status == "posted"
    assert reversal.reversal_of_id == original.id
