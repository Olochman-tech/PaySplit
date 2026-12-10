import importlib.util
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy import event as sqlalchemy_event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.ledger import LedgerTransaction
from app.models.salary_allocation import SalaryAllocation, SalaryAllocationExecution
from app.models.salary_receipt import SalaryReceipt
from app.models.split_rule import SplitRule
from app.models.user import User
from app.models.wallet import Wallet
from app.services.salary_processing import (
    InvalidSalaryAllocationRule,
    process_confirmed_salary,
)


@pytest.fixture
def integrity_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    @sqlalchemy_event.listens_for(engine, "connect")
    def enable_sqlite_foreign_keys(connection, _record):
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    db = Session(engine, autoflush=False, autocommit=False)
    owner = User(
        first_name="Primary", last_name="Owner",
        email=f"primary-{uuid.uuid4().hex}@example.com",
        password_hash="test-hash",
    )
    other = User(
        first_name="Other", last_name="Owner",
        email=f"other-{uuid.uuid4().hex}@example.com",
        password_hash="test-hash",
    )
    db.add_all([owner, other])
    db.flush()
    receipt = SalaryReceipt(
        user_id=owner.id,
        provider="paystack",
        provider_reference=f"PAY-{uuid.uuid4().hex}",
        provider_transaction_id=f"verified-{uuid.uuid4().hex}",
        provider_verified_at=datetime.now(timezone.utc),
        amount_kobo=10000,
        currency="NGN",
        status="pending",
    )
    wallet = Wallet(user_id=owner.id, name="Owner wallet", category="Savings")
    foreign_wallet = Wallet(user_id=other.id, name="Other wallet", category="Savings")
    db.add_all([receipt, wallet, foreign_wallet])
    db.flush()
    execution = SalaryAllocationExecution(
        salary_receipt_id=receipt.id,
        user_id=owner.id,
        salary_kobo=10000,
        total_allocated_kobo=0,
        remaining_kobo=10000,
        status="ready",
    )
    db.add(execution)
    db.commit()
    yield {
        "db": db,
        "owner": owner,
        "other": other,
        "receipt": receipt,
        "wallet": wallet,
        "foreign_wallet": foreign_wallet,
        "execution": execution,
    }
    db.close()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def test_migration_preflight_aborts_on_duplicate_user_accounts():
    migration_path = (
        Path(__file__).parents[1]
        / "migrations"
        / "versions"
        / "d4f7a92c1b63_add_salary_allocation_executions.py"
    )
    spec = importlib.util.spec_from_file_location("salary_allocation_migration", migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE ledger_accounts "
            "(user_id VARCHAR(36), account_type VARCHAR(40))"
        )
        account_owner = str(uuid.uuid4())
        connection.exec_driver_sql(
            "INSERT INTO ledger_accounts (user_id, account_type) VALUES (?, ?)",
            (account_owner, "collection_asset"),
        )
        connection.exec_driver_sql(
            "INSERT INTO ledger_accounts (user_id, account_type) VALUES (?, ?)",
            (account_owner, "collection_asset"),
        )
        with pytest.raises(RuntimeError, match="duplicate user ledger accounts"):
            migration._assert_no_duplicate_user_accounts(connection)
    engine.dispose()


def test_migration_preflight_allows_unique_user_account_pairs():
    migration_path = (
        Path(__file__).parents[1]
        / "migrations"
        / "versions"
        / "d4f7a92c1b63_add_salary_allocation_executions.py"
    )
    spec = importlib.util.spec_from_file_location("salary_allocation_migration_clean", migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE ledger_accounts "
            "(user_id VARCHAR(36), account_type VARCHAR(40))"
        )
        connection.exec_driver_sql(
            "INSERT INTO ledger_accounts (user_id, account_type) VALUES (?, ?)",
            (str(uuid.uuid4()), "collection_asset"),
        )
        migration._assert_no_duplicate_user_accounts(connection)
    engine.dispose()


@pytest.mark.parametrize(
    "changes",
    [
        {"salary_kobo": -1, "total_allocated_kobo": 0, "remaining_kobo": 0},
        {"salary_kobo": 10000, "total_allocated_kobo": -1, "remaining_kobo": 10001},
        {"salary_kobo": 10000, "total_allocated_kobo": 10001, "remaining_kobo": -1},
        {"salary_kobo": 10000, "total_allocated_kobo": 1000, "remaining_kobo": 8000},
        {"salary_kobo": 10000, "total_allocated_kobo": 0, "remaining_kobo": 10000, "status": "unknown"},
    ],
)
def test_execution_check_constraints_reject_invalid_amounts_and_status(integrity_db, changes):
    db = integrity_db["db"]
    execution = integrity_db["execution"]
    for field, value in changes.items():
        setattr(execution, field, value)
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


@pytest.mark.parametrize(
    "changes",
    [
        {"requested_kobo": -1},
        {"available_kobo": -1},
        {"allocated_kobo": -1},
        {"requested_kobo": 50, "allocated_kobo": 51},
        {"available_kobo": 50, "allocated_kobo": 51},
        {"status": "pending"},
        {"destination_type": "invalid"},
        {"allocation_type": "variable"},
        {"status": "skipped", "allocated_kobo": 1},
        {"status": "allocated", "requested_kobo": 1, "allocated_kobo": 2},
    ],
)
def test_allocation_check_constraints_reject_invalid_rows(integrity_db, changes):
    db = integrity_db["db"]
    execution = integrity_db["execution"]
    rule = SplitRule(
        user_id=integrity_db["owner"].id,
        destination_type="wallet",
        destination_id=integrity_db["wallet"].id,
        allocation_type="fixed",
        value=100,
        priority=1,
        status="active",
    )
    db.add(rule)
    db.flush()
    values = {
        "execution_id": execution.id,
        "split_rule_id": rule.id,
        "destination_type": "wallet",
        "destination_id": integrity_db["wallet"].id,
        "allocation_type": "fixed",
        "priority": 1,
        "requested_kobo": 10,
        "available_kobo": 10,
        "allocated_kobo": 10,
        "status": "allocated",
    }
    values.update(changes)
    db.add(SalaryAllocation(**values))
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


@pytest.mark.parametrize("destination_kind", ["invalid_type", "missing", "foreign"])
def test_invalid_active_rule_destination_is_rejected_before_posting(integrity_db, destination_kind):
    db = integrity_db["db"]
    receipt = integrity_db["receipt"]
    wallet = integrity_db["wallet"]
    if destination_kind == "invalid_type":
        destination_type, destination_id = "wallets", wallet.id
    elif destination_kind == "missing":
        destination_type, destination_id = "wallet", uuid.uuid4()
    else:
        destination_type, destination_id = "wallet", integrity_db["foreign_wallet"].id
    rule = SplitRule(
        user_id=receipt.user_id,
        destination_type=destination_type,
        destination_id=destination_id,
        allocation_type="fixed",
        value=100,
        priority=1,
        status="active",
    )
    db.add(rule)
    db.commit()

    with pytest.raises(InvalidSalaryAllocationRule):
        process_confirmed_salary(db, receipt.id, {"id": receipt.provider_transaction_id})
    db.rollback()
    assert db.query(LedgerTransaction).count() == 0
    assert db.query(SalaryAllocationExecution).filter_by(salary_receipt_id=receipt.id).count() == 1
    assert db.query(SalaryAllocation).count() == 0


def test_allocation_result_must_match_validated_rule_destination(integrity_db, monkeypatch):
    from app.services import salary_processing

    db = integrity_db["db"]
    receipt = integrity_db["receipt"]
    wallet = integrity_db["wallet"]
    rule = SplitRule(
        user_id=receipt.user_id,
        destination_type="wallet",
        destination_id=wallet.id,
        allocation_type="fixed",
        value=100,
        priority=1,
        status="active",
    )
    db.add(rule)
    db.commit()
    monkeypatch.setattr(salary_processing, "evaluate_allocations", lambda *_: {
        "salary_kobo": 10000,
        "total_allocated_kobo": 100,
        "remaining_kobo": 9900,
        "allocations": [{
            "rule_id": str(rule.id),
            "destination_type": "wallet",
            "destination_id": str(uuid.uuid4()),
            "allocation_type": "fixed",
            "requested_kobo": 100,
            "available_kobo": 10000,
            "allocated_kobo": 100,
            "status": "allocated",
        }],
    })

    with pytest.raises(InvalidSalaryAllocationRule, match="does not match"):
        process_confirmed_salary(db, receipt.id, {"id": receipt.provider_transaction_id})
    db.rollback()
    assert db.query(LedgerTransaction).count() == 0


def test_execution_database_constraint_rejects_receipt_user_mismatch(integrity_db):
    db = integrity_db["db"]
    receipt = SalaryReceipt(
        user_id=integrity_db["owner"].id,
        provider="paystack",
        provider_reference=f"PAY-{uuid.uuid4().hex}",
        amount_kobo=10000,
        currency="NGN",
        status="pending",
    )
    db.add(receipt)
    db.flush()
    mismatched_execution = SalaryAllocationExecution(
        salary_receipt_id=receipt.id,
        user_id=integrity_db["other"].id,
        salary_kobo=10000,
        total_allocated_kobo=0,
        remaining_kobo=10000,
        status="ready",
    )
    db.add(mismatched_execution)
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_salary_processing_uses_postgresql_row_locks_for_rules_and_destinations(
    integrity_db,
    monkeypatch,
):
    from sqlalchemy.dialects import postgresql

    db = integrity_db["db"]
    receipt = SalaryReceipt(
        user_id=integrity_db["owner"].id,
        provider="paystack",
        provider_reference=f"PAY-{uuid.uuid4().hex}",
        provider_transaction_id=f"verified-{uuid.uuid4().hex}",
        provider_verified_at=datetime.now(timezone.utc),
        amount_kobo=10000,
        currency="NGN",
        status="pending",
    )
    db.add(receipt)
    db.commit()
    wallet = integrity_db["wallet"]
    db.add(SplitRule(
        user_id=receipt.user_id,
        destination_type="wallet",
        destination_id=wallet.id,
        allocation_type="fixed",
        value=100,
        priority=1,
        status="active",
    ))
    db.commit()

    original_scalars = db.scalars
    locked_statements = []

    def capture_and_execute(statement, *args, **kwargs):
        compiled = str(statement.compile(dialect=postgresql.dialect()))
        if "FOR UPDATE" in compiled:
            locked_statements.append(compiled)
        return original_scalars(statement, *args, **kwargs)

    monkeypatch.setattr(db, "scalars", capture_and_execute)
    assert process_confirmed_salary(
        db, receipt.id, {"id": receipt.provider_transaction_id}
    )
    rule_lock = next(sql for sql in locked_statements if "split_rules" in sql)
    wallet_lock = next(sql for sql in locked_statements if "wallets" in sql)
    assert "ORDER BY split_rules.id" in rule_lock
    assert "ORDER BY wallets.id" in wallet_lock
    db.rollback()
