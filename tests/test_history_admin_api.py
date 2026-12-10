import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.core.security import create_access_token
from app.main import app
from app.models.base import Base
from app.models.beneficiary import Beneficiary
from app.models.beneficiary_transfer import BeneficiaryTransfer
from app.models.beneficiary_transfer import BeneficiaryTransfer
from app.models.ledger import LedgerEntry, LedgerTransaction
from app.models.salary_allocation import SalaryAllocation, SalaryAllocationExecution
from app.models.salary_receipt import SalaryReceipt
from app.models.split_rule import SplitRule
from app.models.user import User
from app.models.wallet import Wallet
from app.services.ledger_service import (
    add_ledger_entry, create_ledger_transaction, get_or_create_user_account,
    get_or_create_wallet_account, post_ledger_transaction,
)


@pytest.fixture
def history_api(monkeypatch):
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as client:
        yield client, SessionLocal
    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


def make_user(db, role="user"):
    user = User(
        first_name="History", last_name="User",
        email=f"{uuid.uuid4().hex}@example.com", password_hash="test-hash",
        role=role, is_email_verified=True,
    )
    db.add(user)
    db.flush()
    return user


def auth(user):
    return {"Authorization": f"Bearer {create_access_token(user.id)}"}


def test_wallet_balance_transactions_and_ownership(history_api):
    client, SessionLocal = history_api
    with SessionLocal() as db:
        owner, other = make_user(db), make_user(db)
        wallet = Wallet(user_id=owner.id, name="Rainy Day", category="Savings")
        foreign = Wallet(user_id=other.id, name="Private", category="Savings")
        db.add_all([wallet, foreign])
        db.flush()
        wallet_account = get_or_create_wallet_account(db, owner.id, wallet.id)
        collection = get_or_create_user_account(db, owner.id, "collection_asset")
        transaction = create_ledger_transaction(db, owner.id, "wallet_funding")
        add_ledger_entry(db, transaction.id, collection.id, "debit", 25_000)
        add_ledger_entry(db, transaction.id, wallet_account.id, "credit", 25_000)
        post_ledger_transaction(db, transaction.id)
        db.commit()
        wallet_id, foreign_wallet_id = wallet.id, foreign.id
        headers, foreign_headers = auth(owner), auth(other)

    balance = client.get(f"/api/v1/wallets/{wallet_id}/balance", headers=headers)
    assert balance.status_code == 200
    assert balance.json()["balance_kobo"] == 25_000
    history = client.get(
        f"/api/v1/wallets/{wallet_id}/transactions?transaction_type=wallet_funding&limit=1",
        headers=headers,
    )
    assert history.status_code == 200
    assert history.json()["total"] == 1
    assert history.json()["items"][0]["amount_kobo"] == 25_000
    assert client.get(
        f"/api/v1/wallets/{foreign_wallet_id}/balance", headers=headers
    ).status_code == 404
    assert client.get(
        f"/api/v1/wallets/{wallet_id}/balance", headers=foreign_headers
    ).status_code == 404


def test_wallet_csv_statement_is_owner_scoped_and_safe_for_spreadsheets(history_api, monkeypatch):
    client, SessionLocal = history_api
    with SessionLocal() as db:
        owner, other = make_user(db), make_user(db)
        wallet = Wallet(user_id=owner.id, name="Statement", category="Savings")
        db.add(wallet)
        db.flush()
        wallet_account = get_or_create_wallet_account(db, owner.id, wallet.id)
        collection = get_or_create_user_account(db, owner.id, "collection_asset")
        transaction = create_ledger_transaction(db, owner.id, "wallet_funding")
        add_ledger_entry(db, transaction.id, collection.id, "debit", 12_345)
        add_ledger_entry(db, transaction.id, wallet_account.id, "credit", 12_345)
        post_ledger_transaction(db, transaction.id)
        db.commit()
        wallet_id = wallet.id
        owner_headers, foreign_headers = auth(owner), auth(other)

    statement = client.get(
        f"/api/v1/wallets/{wallet_id}/statement.csv", headers=owner_headers
    )
    assert statement.status_code == 200
    assert statement.headers["content-type"].startswith("text/csv")
    assert "attachment; filename=\"wallet-" in statement.headers["content-disposition"]
    assert "LED-" in statement.text
    assert "12345" in statement.text
    assert client.get(
        f"/api/v1/wallets/{wallet_id}/statement.csv", headers=foreign_headers
    ).status_code == 404

    from app.api import wallets as wallets_api

    monkeypatch.setattr(
        wallets_api,
        "export_wallet_transactions",
        lambda *_args, **_kwargs: [{
            "transaction_id": uuid.uuid4(),
            "reference": '=HYPERLINK("https://example.invalid")',
            "transaction_type": "wallet_funding",
            "status": "posted",
            "direction": "credit",
            "amount_kobo": 1,
            "currency": "NGN",
            "created_at": datetime.now(timezone.utc),
        }],
    )
    safe_statement = client.get(
        f"/api/v1/wallets/{wallet_id}/statement.csv", headers=owner_headers
    )
    assert "'=HYPERLINK" in safe_statement.text


def test_salary_and_beneficiary_histories_are_scoped_and_masked(history_api):
    client, SessionLocal = history_api
    with SessionLocal() as db:
        owner, other = make_user(db), make_user(db)
        receipt = SalaryReceipt(
            user_id=owner.id, provider="paystack", provider_reference=f"salary-{uuid.uuid4().hex}",
            provider_transaction_id="verified-id", provider_verified_at=datetime.now(timezone.utc),
            amount_kobo=50_000, currency="NGN", status="received",
        )
        beneficiary = Beneficiary(
            user_id=owner.id, name="Landlord", category="Rent", bank_name="Bank",
            bank_code="001", account_name="Landlord", account_number_last4="9876",
            recipient_code=f"RCP_{uuid.uuid4().hex}",
        )
        db.add_all([receipt, beneficiary])
        db.flush()
        rule = SplitRule(
            user_id=owner.id, destination_type="beneficiary", destination_id=beneficiary.id,
            allocation_type="fixed", value=20_000, priority=1, status="active",
        )
        db.add(rule)
        db.flush()
        execution = SalaryAllocationExecution(
            salary_receipt_id=receipt.id, user_id=owner.id, salary_kobo=50_000,
            total_allocated_kobo=20_000, remaining_kobo=30_000, status="ready",
        )
        db.add(execution)
        db.flush()
        allocation = SalaryAllocation(
            execution_id=execution.id, split_rule_id=rule.id,
            destination_type="beneficiary", destination_id=beneficiary.id,
            allocation_type="fixed", priority=1, requested_kobo=20_000,
            available_kobo=50_000, allocated_kobo=20_000, status="allocated",
            fulfillment_status="uncertain",
        )
        db.add(allocation)
        db.flush()
        transfer = BeneficiaryTransfer(
            allocation_id=allocation.id, salary_receipt_id=receipt.id, user_id=owner.id,
            beneficiary_id=beneficiary.id, reference=f"ps-{allocation.id.hex}",
            amount_kobo=20_000, currency="NGN", status="uncertain",
        )
        db.add(transfer)
        db.commit()
        receipt_id, beneficiary_id = receipt.id, beneficiary.id
        headers, foreign_headers = auth(owner), auth(other)

    listing = client.get("/api/v1/salary/receipts?limit=10", headers=headers)
    assert listing.status_code == 200
    assert listing.json()["total"] == 1
    detail = client.get(f"/api/v1/salary/receipts/{receipt_id}", headers=headers)
    assert detail.status_code == 200
    allocation_json = detail.json()["allocations"][0]
    assert allocation_json["destination_account_last4"] == "9876"
    assert "account_number" not in allocation_json
    assert client.get(
        f"/api/v1/salary/receipts/{receipt_id}", headers=foreign_headers
    ).status_code == 404
    transfer_history = client.get(
        f"/api/v1/beneficiaries/{beneficiary_id}/transfers?status=uncertain",
        headers=headers,
    )
    assert transfer_history.status_code == 200
    assert transfer_history.json()["total"] == 1
    assert transfer_history.json()["items"][0]["status"] == "uncertain"
    assert "recipient_code" not in transfer_history.text


def test_admin_read_operations_require_admin_role(history_api):
    client, SessionLocal = history_api
    with SessionLocal() as db:
        customer, admin = make_user(db), make_user(db, role="admin")
        db.commit()
        customer_headers, admin_headers = auth(customer), auth(admin)

    assert client.get("/api/v1/admin/users", headers=customer_headers).status_code == 403
    response = client.get("/api/v1/admin/users?email_verified=true", headers=admin_headers)
    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert client.get("/api/v1/admin/summary", headers=admin_headers).json()["users"] == 2


def test_split_preview_uses_priority_original_salary_and_caps_total(history_api):
    client, SessionLocal = history_api
    with SessionLocal() as db:
        user = make_user(db)
        wallet_one = Wallet(user_id=user.id, name="First", category="Savings")
        wallet_two = Wallet(user_id=user.id, name="Second", category="Savings")
        db.add_all([wallet_one, wallet_two])
        db.flush()
        db.add_all([
            SplitRule(
                user_id=user.id, destination_type="wallet", destination_id=wallet_one.id,
                allocation_type="percentage", value=80, priority=1, status="active",
            ),
            SplitRule(
                user_id=user.id, destination_type="wallet", destination_id=wallet_two.id,
                allocation_type="fixed", value=5_000, priority=2, status="active",
            ),
        ])
        db.commit()
        headers = auth(user)

    response = client.post(
        "/api/v1/split-rules/preview", headers=headers,
        json={"salary_kobo": 10_000},
    )
    assert response.status_code == 200
    result = response.json()
    assert [item["allocated_kobo"] for item in result["allocations"]] == [8_000, 0]
    assert result["total_allocated_kobo"] == 8_000
    assert result["remaining_kobo"] == 2_000
