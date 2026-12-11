import importlib.util
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.base import Base
from app.models.beneficiary import Beneficiary
from app.models.ledger import LedgerAccount
from app.models.user import User
from app.models.wallet import Wallet
from app.services.ledger_service import (
    get_or_create_beneficiary_account,
    get_or_create_user_account,
    get_or_create_wallet_account,
)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    Base.metadata.drop_all(engine)
    engine.dispose()


def make_user(db, name="Account Owner"):
    user = User(
        first_name=name.split()[0], last_name=name.split()[-1],
        email=f"{uuid.uuid4().hex}@example.com", password_hash="test-hash",
    )
    db.add(user)
    db.flush()
    return user


def make_beneficiary(db, user, recipient_code=None):
    beneficiary = Beneficiary(
        user_id=user.id, name="Recipient", category="Family", bank_name="Test Bank",
        bank_code="001", account_name="Recipient", account_number_last4="1234",
        recipient_code=recipient_code or f"RCP_{uuid.uuid4().hex}",
    )
    db.add(beneficiary)
    db.flush()
    return beneficiary


def test_one_user_can_have_multiple_wallet_ledger_accounts(db):
    user = make_user(db)
    wallets = [
        Wallet(user_id=user.id, name=f"Wallet {number}", category="Savings")
        for number in (1, 2)
    ]
    db.add_all(wallets)
    db.flush()

    accounts = [get_or_create_wallet_account(db, user.id, wallet.id) for wallet in wallets]
    db.flush()

    assert len({account.id for account in accounts}) == 2
    assert {account.wallet_id for account in accounts} == {wallet.id for wallet in wallets}
    assert {account.account_type for account in accounts} == {"wallet_liability"}


def test_user_level_account_type_is_unique_per_user(db):
    user = make_user(db)
    first = get_or_create_user_account(db, user.id, "collection_asset")
    duplicate = LedgerAccount(
        user_id=user.id, account_type="collection_asset", name="Duplicate Collection",
        normal_balance="debit", currency="NGN",
    )
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.add(duplicate)
            db.flush()
    assert db.get(LedgerAccount, first.id) is not None


def test_user_level_account_index_has_matching_sqlite_and_postgresql_predicates():
    index = next(
        index for index in LedgerAccount.__table__.indexes
        if index.name == "uq_ledger_user_account_type"
    )

    assert index.unique is True
    expected = "user_id IS NOT NULL AND wallet_id IS NULL AND beneficiary_id IS NULL"
    assert str(index.dialect_options["sqlite"]["where"]) == expected
    assert str(index.dialect_options["postgresql"]["where"]) == expected
    assert "unallocated_liability" in str(
        next(
            constraint for constraint in LedgerAccount.__table__.constraints
            if constraint.name == "ck_ledger_account_destination_type"
        ).sqltext
    )


def test_different_users_can_have_same_user_level_account_type(db):
    first_user = make_user(db, "First Owner")
    second_user = make_user(db, "Second Owner")
    first = get_or_create_user_account(db, first_user.id, "collection_asset")
    second = get_or_create_user_account(db, second_user.id, "collection_asset")

    assert first.id != second.id
    assert first.user_id != second.user_id


def test_global_platform_account_and_user_owned_accounts_have_valid_shapes(db):
    user = make_user(db)
    collection = get_or_create_user_account(db, user.id, "collection_asset")
    unallocated = get_or_create_user_account(db, user.id, "unallocated_liability")
    platform = LedgerAccount(
        user_id=None, account_type="platform_asset", name="Platform Funds",
        normal_balance="debit", currency="NGN",
    )
    db.add(platform)
    db.flush()

    assert collection.user_id == user.id
    assert unallocated.user_id == user.id
    assert platform.user_id is None
    assert platform.wallet_id is None
    assert platform.beneficiary_id is None


@pytest.mark.parametrize("destination_type", ["wallet", "beneficiary"])
def test_each_destination_has_at_most_one_ledger_account(db, destination_type):
    user = make_user(db)
    if destination_type == "wallet":
        destination = Wallet(user_id=user.id, name="Savings", category="Savings")
        db.add(destination)
        db.flush()
        first = get_or_create_wallet_account(db, user.id, destination.id)
        duplicate = LedgerAccount(
            user_id=user.id, wallet_id=destination.id, account_type="wallet_liability",
            name="Duplicate Wallet Account", normal_balance="credit", currency="NGN",
        )
    else:
        destination = make_beneficiary(db, user)
        first = get_or_create_beneficiary_account(db, user.id, destination.id)
        duplicate = LedgerAccount(
            user_id=user.id, beneficiary_id=destination.id,
            account_type="beneficiary_payable", name="Duplicate Payable",
            normal_balance="credit", currency="NGN",
        )

    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.add(duplicate)
            db.flush()
    assert db.get(LedgerAccount, first.id) is not None


@pytest.mark.parametrize(
    "account_type,wallet_id,beneficiary_id,ownerless",
    [
        ("wallet_liability", None, None, False),
        ("beneficiary_payable", None, None, False),
        ("collection_asset", uuid.uuid4(), None, False),
        ("unallocated_liability", None, uuid.uuid4(), False),
        ("wallet_liability", uuid.uuid4(), uuid.uuid4(), False),
        ("platform_asset", None, None, False),
        ("collection_asset", None, None, True),
        ("unallocated_liability", None, None, True),
    ],
)
def test_invalid_account_type_destination_shapes_are_rejected(
    db, account_type, wallet_id, beneficiary_id, ownerless,
):
    user = make_user(db)
    account = LedgerAccount(
        user_id=None if ownerless else user.id,
        wallet_id=wallet_id, beneficiary_id=beneficiary_id,
        account_type=account_type, name="Invalid Shape", normal_balance="credit",
        currency="NGN",
    )
    db.add(account)
    with pytest.raises(IntegrityError):
        db.flush()


def _load_migration():
    migration_path = (
        Path(__file__).parents[1] / "migrations" / "versions"
        / "b3d9f20a761c_scope_ledger_account_uniqueness.py"
    )
    spec = importlib.util.spec_from_file_location("ledger_account_scope_migration", migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


@pytest.fixture
def migration_connection():
    engine = create_engine("sqlite://")
    connection = engine.connect()
    connection.execute(text(
        "CREATE TABLE ledger_accounts (id text, user_id text, account_type text, "
        "wallet_id text, beneficiary_id text)"
    ))
    connection.execute(text("CREATE TABLE wallets (id text, user_id text)"))
    connection.execute(text("CREATE TABLE beneficiaries (id text, user_id text)"))
    connection.commit()
    yield connection
    connection.close()
    engine.dispose()


def test_migration_upgrade_preflight_rejects_duplicate_user_level_accounts(migration_connection):
    user_id = str(uuid.uuid4())
    migration_connection.execute(text(
        "INSERT INTO ledger_accounts VALUES (:id1, :user, 'collection_asset', NULL, NULL), "
        "(:id2, :user, 'collection_asset', NULL, NULL)"
    ), {"id1": str(uuid.uuid4()), "id2": str(uuid.uuid4()), "user": user_id})
    migration_connection.commit()

    with pytest.raises(RuntimeError, match="duplicate user-level accounts"):
        _load_migration()._assert_upgrade_data_is_valid(migration_connection)


def test_migration_upgrade_preflight_allows_distinct_wallet_accounts(migration_connection):
    user_id = str(uuid.uuid4())
    migration_connection.execute(text(
        "INSERT INTO ledger_accounts VALUES (:id1, :user, 'wallet_liability', :wallet1, NULL), "
        "(:id2, :user, 'wallet_liability', :wallet2, NULL)"
    ), {
        "id1": str(uuid.uuid4()), "id2": str(uuid.uuid4()), "user": user_id,
        "wallet1": str(uuid.uuid4()), "wallet2": str(uuid.uuid4()),
    })
    migration_connection.commit()

    _load_migration()._assert_upgrade_data_is_valid(migration_connection)


def test_migration_downgrade_preflight_refuses_multiple_wallet_accounts(migration_connection):
    user_id = str(uuid.uuid4())
    migration_connection.execute(text(
        "INSERT INTO ledger_accounts VALUES (:id1, :user, 'wallet_liability', :wallet1, NULL), "
        "(:id2, :user, 'wallet_liability', :wallet2, NULL)"
    ), {
        "id1": str(uuid.uuid4()), "id2": str(uuid.uuid4()), "user": user_id,
        "wallet1": str(uuid.uuid4()), "wallet2": str(uuid.uuid4()),
    })
    migration_connection.commit()

    with pytest.raises(RuntimeError, match="old broad constraint cannot be restored"):
        _load_migration()._assert_old_constraint_can_be_restored(migration_connection)


def test_migration_preflights_allow_safe_empty_downgrade(migration_connection):
    migration = _load_migration()
    migration._assert_upgrade_data_is_valid(migration_connection)
    migration._assert_old_constraint_can_be_restored(migration_connection)


def test_owner_scope_migration_rejects_invalid_rows_before_ddl(
    migration_connection, monkeypatch,
):
    migration_path = (
        Path(__file__).parents[1] / "migrations" / "versions"
        / "c2a68f14b903_require_ledger_account_owners.py"
    )
    spec = importlib.util.spec_from_file_location("ledger_owner_migration", migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    migration_connection.execute(text(
        "INSERT INTO ledger_accounts VALUES (:id, :user, 'platform_asset', NULL, NULL)"
    ), {"id": str(uuid.uuid4()), "user": str(uuid.uuid4())})
    migration_connection.commit()

    from alembic import op
    ddl_calls = []
    monkeypatch.setattr(op, "get_bind", lambda: migration_connection)
    monkeypatch.setattr(op, "drop_constraint", lambda *args, **kwargs: ddl_calls.append("drop"))
    monkeypatch.setattr(op, "create_check_constraint", lambda *args, **kwargs: ddl_calls.append("create"))

    with pytest.raises(RuntimeError, match="violate the required account shape"):
        migration.upgrade()
    assert ddl_calls == []


@pytest.mark.parametrize(
    "destination_type,account_type,missing_reference",
    [
        ("wallet", "wallet_liability", False),
        ("beneficiary", "beneficiary_payable", False),
        ("wallet", "wallet_liability", True),
        ("beneficiary", "beneficiary_payable", True),
    ],
)
def test_owner_scope_migration_rejects_cross_owner_or_missing_destinations_before_ddl(
    migration_connection, monkeypatch, destination_type, account_type, missing_reference,
):
    migration_path = (
        Path(__file__).parents[1] / "migrations" / "versions"
        / "c2a68f14b903_require_ledger_account_owners.py"
    )
    spec = importlib.util.spec_from_file_location("ledger_destination_owner_migration", migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    account_owner = str(uuid.uuid4())
    destination_owner = str(uuid.uuid4())
    destination_id = str(uuid.uuid4())
    destination_table = "wallets" if destination_type == "wallet" else "beneficiaries"

    if not missing_reference:
        migration_connection.execute(text(
            f"INSERT INTO {destination_table} (id, user_id) VALUES (:id, :owner)"
        ), {"id": destination_id, "owner": destination_owner})
    migration_connection.execute(text(
        f"INSERT INTO ledger_accounts "
        f"(id, user_id, account_type, wallet_id, beneficiary_id) "
        f"VALUES (:id, :owner, :type, "
        f"{'NULL' if destination_type == 'beneficiary' else ':destination'}, "
        f"{'NULL' if destination_type == 'wallet' else ':destination'})"
    ), {
        "id": str(uuid.uuid4()), "owner": account_owner,
        "type": account_type, "destination": destination_id,
    })
    migration_connection.commit()

    from alembic import op
    ddl_calls = []
    monkeypatch.setattr(op, "get_bind", lambda: migration_connection)
    monkeypatch.setattr(op, "drop_constraint", lambda *args, **kwargs: ddl_calls.append("drop"))
    monkeypatch.setattr(op, "create_check_constraint", lambda *args, **kwargs: ddl_calls.append("create"))

    expected_type = "wallet" if destination_type == "wallet" else "beneficiary"
    with pytest.raises(RuntimeError, match=expected_type):
        migration.upgrade()
    assert ddl_calls == []
