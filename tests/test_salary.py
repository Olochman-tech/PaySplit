import hashlib
import hmac
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.main import app
from app.core.database import get_db
from app.models.base import Base
from app.models.user import User
from app.models.kyc import KYC
from app.models.beneficiary import Beneficiary
from app.models.beneficiary_transfer import BeneficiaryTransfer
from app.models.salary_receipt import SalaryReceipt
from app.models.webhook_event import WebhookEvent
from app.models.ledger import LedgerAccount, LedgerEntry, LedgerTransaction
from app.models.notification_outbox import NotificationOutbox
from app.models.salary_allocation import SalaryAllocation, SalaryAllocationExecution
from app.models.salary_recovery_audit import SalaryReceiptRecoveryAudit
from app.models.split_rule import SplitRule
from app.models.wallet import Wallet
from app.core.security import create_access_token
from app.providers.paystack import PaystackAPIError, PaystackTransferUncertain
from app.services.salary_processing import evaluate_allocations as evaluate_salary_allocations
from app.services.email_service import EmailDeliveryUnavailable
from app.services.notification_outbox_service import deliver_pending_notifications
from app.services.wallet_service import get_wallet_balance
from tests.helpers import verify_latest_registered_email


@pytest.fixture
def salary_test_environment(monkeypatch):
    monkeypatch.setattr(
        "app.api.salary.deliver_pending_notifications",
        lambda *_args: {},
    )
    monkeypatch.setattr(
        "app.api.paystack_webhook.deliver_pending_notifications",
        lambda *_args: {},
    )
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool
    )

    Base.metadata.create_all(bind=engine)

    TestingSessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False
    )

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as client:
        yield client, TestingSessionLocal

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def register_and_login(client):
    email = f"salary-{uuid.uuid4().hex}@example.com"
    password = "SecurePass123"

    registration = client.post(
        "/api/v1/auth/register",
        json={
            "first_name": "Salary",
            "last_name": "Tester",
            "email": email,
            "password": password,
            "confirm_password": password
        }
    )

    assert registration.status_code == 201
    verify_latest_registered_email(client)

    login = client.post(
        "/api/v1/auth/login",
        json={
            "email": email,
            "password": password
        }
    )

    assert login.status_code == 200

    return email, {
        "Authorization": f"Bearer {login.json()['access_token']}"
    }


def test_salary_payment_requires_approved_kyc(
    salary_test_environment
):
    client, SessionLocal = salary_test_environment

    _, headers = register_and_login(client)

    response = client.post(
        "/api/v1/salary/payments",
        headers=headers,
        json={"amount_naira": 5000}
    )

    assert response.status_code == 403
    assert "KYC" in response.json()["detail"]


def test_approved_user_can_initialize_salary_payment(
    salary_test_environment,
    monkeypatch
):
    client, SessionLocal = salary_test_environment

    email, headers = register_and_login(client)

    with SessionLocal() as db:
        user = db.query(User).filter(User.email == email).first()
        db.add(KYC(user_id=user.id, status="approved"))
        db.commit()

    def mock_initialize_transaction(
        email,
        amount_kobo,
        reference,
        metadata
    ):
        assert email
        assert amount_kobo == 500000
        assert metadata["type"] == "salary"

        return {
            "authorization_url": "https://checkout.example.com/test",
            "reference": reference
        }

    monkeypatch.setattr(
        "app.api.salary.initialize_transaction",
        mock_initialize_transaction
    )

    response = client.post(
        "/api/v1/salary/payments",
        headers=headers,
        json={"amount_naira": 5000}
    )

    assert response.status_code == 201

    data = response.json()

    assert data["status"] == "pending"
    assert data["authorization_url"] == (
        "https://checkout.example.com/test"
    )

    with SessionLocal() as db:
        receipt = db.query(SalaryReceipt).filter(
            SalaryReceipt.provider_reference == data["reference"]
        ).first()

        assert receipt is not None
        assert receipt.amount_kobo == 500000
        assert receipt.status == "pending"


def test_paystack_webhook_verifies_and_deduplicates_payment(
    salary_test_environment,
    monkeypatch
):
    client, SessionLocal = salary_test_environment
    delivery_observations = []

    def smtp_failure(*_args):
        raise EmailDeliveryUnavailable("private SMTP response")

    monkeypatch.setattr(
        "app.services.notification_outbox_service.email_service.send_email",
        smtp_failure,
    )
    real_delivery = deliver_pending_notifications

    def deliver_after_commit(db):
        with SessionLocal() as verification_db:
            committed_receipt = verification_db.scalar(
                select(SalaryReceipt).where(
                    SalaryReceipt.provider_reference == "PAY-TEST-123"
                )
            )
            assert committed_receipt.status == "received"
            assert verification_db.query(NotificationOutbox).count() == 3
            delivery_observations.append(True)
        return real_delivery(db)

    monkeypatch.setattr(
        "app.api.paystack_webhook.deliver_pending_notifications",
        deliver_after_commit,
    )

    secret = "test-paystack-secret"
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", secret)

    with SessionLocal() as db:
        user = User(
            first_name="Webhook",
            last_name="Tester",
            email=f"webhook-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash"
        )
        db.add(user)
        db.flush()

        receipt = SalaryReceipt(
            user_id=user.id,
            provider="paystack",
            provider_reference="PAY-TEST-123",
            amount_kobo=250000,
            currency="NGN",
            status="pending"
        )
        db.add(receipt)
        wallet = Wallet(
            user_id=user.id,
            name="Savings",
            category="Savings",
        )
        db.add(wallet)
        db.flush()
        db.add(SplitRule(
            user_id=user.id,
            destination_type="wallet",
            destination_id=wallet.id,
            allocation_type="percentage",
            value=20,
            priority=1,
            status="active",
        ))
        db.commit()

    def mock_verify_transaction(reference):
        assert reference == "PAY-TEST-123"

        return {
            "status": "success",
            "reference": "PAY-TEST-123",
            "amount": 250000,
            "currency": "NGN",
            "id": 987654
        }

    monkeypatch.setattr(
        "app.api.paystack_webhook.verify_transaction",
        mock_verify_transaction
    )

    payload = {
        "event": "charge.success",
        "data": {
            "reference": "PAY-TEST-123",
            "id": 987654
        }
    }

    body = json.dumps(payload).encode("utf-8")

    signature = hmac.new(
        secret.encode("utf-8"),
        body,
        hashlib.sha512
    ).hexdigest()

    headers = {
        "x-paystack-signature": signature,
        "content-type": "application/json"
    }

    response = client.post(
        "/api/v1/webhooks/paystack",
        content=body,
        headers=headers
    )

    assert response.status_code == 200
    assert response.json()["status"] == "success"

    with SessionLocal() as db:
        receipt = db.query(SalaryReceipt).filter(
            SalaryReceipt.provider_reference == "PAY-TEST-123"
        ).first()

        assert receipt.status == "received"
        assert receipt.provider_transaction_id == "987654"
        assert receipt.received_at is not None
        ledger_transaction = db.query(LedgerTransaction).filter(
            LedgerTransaction.idempotency_key == f"salary-receipt:{receipt.id}"
        ).one()
        assert ledger_transaction.status == "posted"
        assert ledger_transaction.transaction_type == "salary_received"
        entries = db.query(LedgerEntry).filter(
            LedgerEntry.transaction_id == ledger_transaction.id
        ).all()
        assert len(entries) == 2
        assert {(entry.entry_type, entry.amount_kobo) for entry in entries} == {
            ("debit", 250000), ("credit", 250000)
        }
        accounts = {
            account.id: account.account_type
            for account in db.query(LedgerAccount).all()
        }
        assert {accounts[entry.account_id]: entry.entry_type for entry in entries} == {
            "collection_asset": "debit",
            "unallocated_liability": "credit",
        }
        execution = db.query(SalaryAllocationExecution).filter_by(
            salary_receipt_id=receipt.id
        ).one()
        assert execution.status == "ready"
        assert execution.salary_kobo == 250000
        assert execution.total_allocated_kobo == 50000
        assert execution.remaining_kobo == 200000
        allocations = db.query(SalaryAllocation).filter_by(
            execution_id=execution.id
        ).all()
        assert len(allocations) == 1
        assert allocations[0].allocated_kobo == 50000
        assert allocations[0].status == "allocated"
        notifications = db.query(NotificationOutbox).order_by(
            NotificationOutbox.notification_type
        ).all()
        receipt_owner = db.get(User, receipt.user_id)
        assert {item.notification_type for item in notifications} == {
            "salary_received",
            "salary_allocation_completed",
            "wallet_allocation_completed",
        }
        assert {item.recipient_email for item in notifications} == {
            receipt_owner.email
        }
        assert {item.idempotency_key for item in notifications} == {
            f"salary-received:{receipt.id}",
            f"salary-allocation-completed:{execution.id}",
            f"wallet-allocation-completed:{allocations[0].id}",
        }
        assert next(
            item for item in notifications
            if item.notification_type == "wallet_allocation_completed"
        ).message == "NGN 500.00 has been credited to your Savings wallet."

    duplicate = client.post(
        "/api/v1/webhooks/paystack",
        content=body,
        headers=headers
    )

    assert duplicate.status_code == 200
    assert duplicate.json()["status"] == "duplicate"
    assert delivery_observations == [True, True]

    with SessionLocal() as db:
        assert db.query(LedgerTransaction).filter_by(
            idempotency_key=f"salary-receipt:{receipt.id}"
        ).count() == 1
        assert db.query(SalaryAllocationExecution).filter_by(
            salary_receipt_id=receipt.id
        ).count() == 1
        assert db.query(NotificationOutbox).count() == 3
        assert all(
            item.status == "pending"
            and item.last_error_category == "email_delivery_unavailable"
            for item in db.query(NotificationOutbox).all()
        )
        assert db.query(NotificationOutbox).count() == 3


def test_failed_allocation_rolls_back_and_retry_posts_once(
    salary_test_environment,
    monkeypatch,
):
    client, SessionLocal = salary_test_environment
    secret = "test-paystack-secret"
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", secret)
    user_id, receipt_id = create_pending_receipt(SessionLocal)

    monkeypatch.setattr(
        "app.api.paystack_webhook.verify_transaction",
        lambda reference: {
            "status": "success", "reference": "PAY-RETRY", "amount": 120000,
            "currency": "NGN", "id": 765,
        },
    )

    def failing_evaluation(*args, **kwargs):
        raise RuntimeError("temporary allocation persistence failure")

    monkeypatch.setattr(
        "app.services.salary_processing.evaluate_allocations", failing_evaluation
    )
    first = post_salary_webhook(client, secret, "PAY-RETRY", 765)
    assert first.status_code == 503

    with SessionLocal() as db:
        assert db.get(SalaryReceipt, receipt_id).status == "pending"
        assert db.query(LedgerTransaction).count() == 0
        assert db.query(SalaryAllocationExecution).count() == 0
        assert db.query(NotificationOutbox).count() == 0

    monkeypatch.setattr(
        "app.services.salary_processing.evaluate_allocations",
        evaluate_salary_allocations,
    )
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", secret)
    monkeypatch.setattr(
        "app.api.paystack_webhook.verify_transaction",
        lambda reference: {
            "status": "success", "reference": "PAY-RETRY", "amount": 120000,
            "currency": "NGN", "id": 765,
        },
    )
    retried = post_salary_webhook(client, secret, "PAY-RETRY", 765)
    assert retried.status_code == 200
    assert retried.json()["status"] == "success"
    with SessionLocal() as db:
        receipt = db.get(SalaryReceipt, receipt_id)
        assert receipt.user_id == user_id
        assert receipt.status == "received"
        assert db.query(LedgerTransaction).count() == 1
        assert db.query(LedgerEntry).count() == 2
        assert db.query(SalaryAllocationExecution).count() == 1
        assert db.query(NotificationOutbox).count() == 2


def test_no_active_rules_persists_empty_execution_and_no_overallocation(
    salary_test_environment,
    monkeypatch,
):
    client, SessionLocal = salary_test_environment
    secret = "test-paystack-secret"
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", secret)
    _, receipt_id = create_pending_receipt(SessionLocal, reference="PAY-NORULES")
    monkeypatch.setattr(
        "app.api.paystack_webhook.verify_transaction",
        lambda reference: {
            "status": "success", "reference": reference, "amount": 120000,
            "currency": "NGN", "id": 321,
        },
    )
    assert post_salary_webhook(client, secret, "PAY-NORULES", 321).status_code == 200

    with SessionLocal() as db:
        execution = db.query(SalaryAllocationExecution).filter_by(
            salary_receipt_id=receipt_id
        ).one()
        assert execution.total_allocated_kobo == 0
        assert execution.remaining_kobo == 120000
        assert db.query(SalaryAllocation).filter_by(execution_id=execution.id).count() == 0


def test_persisted_allocations_never_exceed_confirmed_salary(
    salary_test_environment,
    monkeypatch,
):
    client, SessionLocal = salary_test_environment
    secret = "test-paystack-secret"
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", secret)
    user_id, receipt_id = create_pending_receipt(SessionLocal, reference="PAY-CAP")
    with SessionLocal() as db:
        for priority, allocation_type, value in [
            (1, "percentage", 80),
            (2, "fixed", 50000),
            (3, "percentage", 80),
        ]:
            wallet = Wallet(
                user_id=user_id, name=f"Wallet {priority}", category="Savings"
            )
            db.add(wallet)
            db.flush()
            db.add(SplitRule(
                user_id=user_id,
                destination_type="wallet",
                destination_id=wallet.id,
                allocation_type=allocation_type,
                value=value,
                priority=priority,
                status="active",
            ))
        db.commit()
    monkeypatch.setattr(
        "app.api.paystack_webhook.verify_transaction",
        lambda reference: {
            "status": "success", "reference": reference, "amount": 120000,
            "currency": "NGN", "id": 654,
        },
    )

    response = post_salary_webhook(client, secret, "PAY-CAP", 654)
    assert response.status_code == 200
    with SessionLocal() as db:
        execution = db.query(SalaryAllocationExecution).filter_by(
            salary_receipt_id=receipt_id
        ).one()
        allocations = db.query(SalaryAllocation).filter_by(
            execution_id=execution.id
        ).all()
        assert sum(item.allocated_kobo for item in allocations) == execution.total_allocated_kobo
        assert execution.total_allocated_kobo <= execution.salary_kobo
        assert execution.remaining_kobo + execution.total_allocated_kobo == execution.salary_kobo
        assert [item.status for item in sorted(allocations, key=lambda item: item.priority)] == [
            "allocated", "skipped", "skipped"
        ]


def test_concurrent_duplicate_webhooks_create_one_salary_posting(
    tmp_path, monkeypatch
):
    database_path = tmp_path / "concurrent-webhooks.sqlite"
    engine = create_engine(
        f"sqlite:///{database_path}",
        connect_args={"check_same_thread": False, "timeout": 10},
    )
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    secret = "test-paystack-secret"
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", secret)
    monkeypatch.setattr(
        "app.api.paystack_webhook.verify_transaction",
        lambda reference: {
            "status": "success", "reference": reference, "amount": 120000,
            "currency": "NGN", "id": 777,
        },
    )
    with TestingSessionLocal() as db:
        user = User(
            first_name="Concurrent", last_name="Tester",
            email=f"concurrent-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash",
        )
        db.add(user)
        db.flush()
        receipt = SalaryReceipt(
            user_id=user.id, provider="paystack", provider_reference="PAY-CONCURRENT",
            amount_kobo=120000, currency="NGN", status="pending",
        )
        db.add(receipt)
        db.commit()
        receipt_id = receipt.id

    try:
        with TestClient(app) as client_one, TestClient(app) as client_two:
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [
                    pool.submit(post_salary_webhook, client_one, secret, "PAY-CONCURRENT", 777),
                    pool.submit(post_salary_webhook, client_two, secret, "PAY-CONCURRENT", 777),
                ]
                responses = [future.result() for future in futures]
            assert all(response.status_code in {200, 503} for response in responses)
            if any(response.status_code == 503 for response in responses):
                # A transient SQLite write-lock response is safely retried; the
                # receipt lock and uniqueness keys still permit only one post.
                retry = client_one.post(
                    "/api/v1/webhooks/paystack",
                    content=json.dumps({
                        "event": "charge.success",
                        "data": {"reference": "PAY-CONCURRENT", "id": 777},
                    }).encode("utf-8"),
                    headers={
                        "x-paystack-signature": hmac.new(
                            secret.encode("utf-8"),
                            json.dumps({
                                "event": "charge.success",
                                "data": {"reference": "PAY-CONCURRENT", "id": 777},
                            }).encode("utf-8"),
                            hashlib.sha512,
                        ).hexdigest(),
                    },
                )
                assert retry.status_code == 200
        with TestingSessionLocal() as db:
            assert db.get(SalaryReceipt, receipt_id).status == "received"
            assert db.query(LedgerTransaction).filter_by(
                idempotency_key=f"salary-receipt:{receipt_id}"
            ).count() == 1
            assert db.query(LedgerEntry).count() == 2
            assert db.query(SalaryAllocationExecution).filter_by(
                salary_receipt_id=receipt_id
            ).count() == 1
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def test_eligible_receipt_listing_is_verified_unprocessed_and_owner_scoped(
    salary_test_environment,
):
    client, SessionLocal = salary_test_environment
    with SessionLocal() as db:
        owner = User(
            first_name="Eligible", last_name="Owner",
            email=f"eligible-owner-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash",
        )
        other = User(
            first_name="Other", last_name="Owner",
            email=f"eligible-other-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash",
        )
        db.add_all([owner, other])
        db.flush()
        eligible = SalaryReceipt(
            user_id=owner.id, provider="paystack", provider_reference="PAY-ELIGIBLE",
            provider_transaction_id="txn-eligible", provider_verified_at=datetime.now(timezone.utc),
            amount_kobo=120000, currency="NGN", status="pending",
        )
        initialization_failed = SalaryReceipt(
            user_id=owner.id, provider="paystack", provider_reference="PAY-INIT-FAILED",
            provider_transaction_id="txn-init-failed",
            provider_verified_at=datetime.now(timezone.utc), amount_kobo=100000,
            currency="NGN", status="initialization_failed",
        )
        unverified = SalaryReceipt(
            user_id=owner.id, provider="paystack", provider_reference="PAY-UNVERIFIED",
            amount_kobo=100000, currency="NGN", status="pending",
        )
        already_received = SalaryReceipt(
            user_id=owner.id, provider="paystack", provider_reference="PAY-RECEIVED",
            provider_transaction_id="txn-received", provider_verified_at=datetime.now(timezone.utc),
            amount_kobo=100000, currency="NGN", status="received",
        )
        other_owner = SalaryReceipt(
            user_id=other.id, provider="paystack", provider_reference="PAY-OTHER-OWNER",
            provider_transaction_id="txn-other", provider_verified_at=datetime.now(timezone.utc),
            amount_kobo=100000, currency="NGN", status="pending",
        )
        already_allocated = SalaryReceipt(
            user_id=owner.id, provider="paystack", provider_reference="PAY-ALLOCATED",
            provider_transaction_id="txn-allocated", provider_verified_at=datetime.now(timezone.utc),
            amount_kobo=100000, currency="NGN", status="pending",
        )
        db.add_all([
            eligible, initialization_failed, unverified, already_received,
            other_owner, already_allocated,
        ])
        db.flush()
        db.add(SalaryAllocationExecution(
            salary_receipt_id=already_allocated.id,
            user_id=owner.id,
            salary_kobo=100000,
            total_allocated_kobo=0,
            remaining_kobo=100000,
            status="ready",
        ))
        db.commit()
        owner_id = owner.id
        eligible_ids = {str(eligible.id), str(initialization_failed.id)}
        owner_token = create_access_token(owner_id)

    response = client.get(
        "/api/v1/salary/receipts?eligible_only=true",
        headers={"Authorization": f"Bearer {owner_token}"},
    )

    assert response.status_code == 200
    assert {item["id"] for item in response.json()["items"]} == eligible_ids


def test_run_now_rejects_unverified_and_foreign_receipts(salary_test_environment, monkeypatch):
    client, SessionLocal = salary_test_environment
    with SessionLocal() as db:
        owner = User(
            first_name="Run", last_name="Owner",
            email=f"run-owner-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash",
        )
        other = User(
            first_name="Other", last_name="Owner",
            email=f"run-other-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash",
        )
        db.add_all([owner, other])
        db.flush()
        unverified = SalaryReceipt(
            user_id=owner.id, provider="paystack", provider_reference="PAY-RUN-UNVERIFIED",
            amount_kobo=120000, currency="NGN", status="pending",
        )
        foreign = SalaryReceipt(
            user_id=other.id, provider="paystack", provider_reference="PAY-RUN-FOREIGN",
            provider_transaction_id="txn-foreign", provider_verified_at=datetime.now(timezone.utc),
            amount_kobo=120000, currency="NGN", status="pending",
        )
        db.add_all([unverified, foreign])
        db.commit()
        unverified_id = unverified.id
        foreign_id = foreign.id
        owner_token = create_access_token(owner.id)

    def unexpected_provider_call(*args, **kwargs):
        raise AssertionError("Run Now must use stored verification evidence.")

    monkeypatch.setattr("app.api.salary.verify_transaction", unexpected_provider_call)
    headers = {"Authorization": f"Bearer {owner_token}"}
    unverified_response = client.post(
        f"/api/v1/salary/receipts/{unverified_id}/run-now",
        headers=headers,
        json={
            "amount_kobo": 1,
            "provider_reference": "forged",
            "provider_verified": True,
        },
    )
    foreign_response = client.post(
        f"/api/v1/salary/receipts/{foreign_id}/run-now",
        headers=headers,
    )

    assert unverified_response.status_code == 409
    assert foreign_response.status_code == 404
    with SessionLocal() as db:
        assert db.query(LedgerTransaction).count() == 0
        assert db.query(SalaryAllocationExecution).count() == 0


def test_run_now_processes_stored_receipt_once_and_preserves_wallet_balance(
    salary_test_environment,
    monkeypatch,
):
    client, SessionLocal = salary_test_environment
    delivery_observations = []

    def smtp_failure(*_args):
        raise EmailDeliveryUnavailable("private SMTP response")

    monkeypatch.setattr(
        "app.services.notification_outbox_service.email_service.send_email",
        smtp_failure,
    )
    real_delivery = deliver_pending_notifications

    def deliver_after_commit(db):
        with SessionLocal() as verification_db:
            committed_receipt = verification_db.get(SalaryReceipt, receipt_id)
            assert committed_receipt.status == "received"
            assert verification_db.query(NotificationOutbox).count() == 3
            delivery_observations.append(True)
        return real_delivery(db)

    monkeypatch.setattr(
        "app.api.salary.deliver_pending_notifications",
        deliver_after_commit,
    )
    with SessionLocal() as db:
        user = User(
            first_name="Run", last_name="Owner",
            email=f"run-success-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash",
        )
        db.add(user)
        db.flush()
        receipt = SalaryReceipt(
            user_id=user.id, provider="paystack", provider_reference="PAY-RUN-SUCCESS",
            provider_transaction_id="txn-run-success",
            provider_verified_at=datetime.now(timezone.utc), amount_kobo=120000,
            currency="NGN", status="pending",
        )
        wallet = Wallet(user_id=user.id, name="Run wallet", category="Savings")
        db.add_all([receipt, wallet])
        db.flush()
        db.add(SplitRule(
            user_id=user.id,
            destination_type="wallet",
            destination_id=wallet.id,
            allocation_type="fixed",
            value=10000,
            priority=1,
            status="active",
        ))
        db.commit()
        receipt_id = receipt.id
        wallet_id = wallet.id
        user_id = user.id
        token = create_access_token(user_id)

    def unexpected_provider_call(*args, **kwargs):
        raise AssertionError("Run Now must not reverify an already verified payment.")

    monkeypatch.setattr("app.api.salary.verify_transaction", unexpected_provider_call)
    headers = {"Authorization": f"Bearer {token}"}
    endpoint = f"/api/v1/salary/receipts/{receipt_id}/run-now"
    first = client.post(
        endpoint,
        headers=headers,
        json={"amount_kobo": 1, "provider_reference": "not-used"},
    )
    assert first.status_code == 200
    assert first.json()["status"] == "success"
    assert first.json()["transfer_statuses"] == []

    with SessionLocal() as db:
        balance_after_first = get_wallet_balance(db, user_id, wallet_id)["balance_kobo"]
        transaction_count = db.query(LedgerTransaction).count()
        entry_count = db.query(LedgerEntry).count()
        allocation_count = db.query(SalaryAllocation).count()
        assert balance_after_first == 10000
        assert db.query(SalaryAllocationExecution).filter_by(
            salary_receipt_id=receipt_id
        ).count() == 1

    repeated = client.post(endpoint, headers=headers)
    assert repeated.status_code == 200
    assert repeated.json()["status"] == "already_processed"
    assert delivery_observations == [True, True]

    with SessionLocal() as db:
        assert get_wallet_balance(db, user_id, wallet_id)["balance_kobo"] == balance_after_first
        assert db.query(LedgerTransaction).count() == transaction_count
        assert db.query(LedgerEntry).count() == entry_count
        assert db.query(SalaryAllocation).count() == allocation_count
        assert db.query(NotificationOutbox).count() == 3
        assert all(
            item.status == "pending"
            and item.last_error_category == "email_delivery_unavailable"
            for item in db.query(NotificationOutbox).all()
        )


def test_run_now_does_not_resubmit_uncertain_beneficiary_transfer(
    salary_test_environment,
    monkeypatch,
):
    client, SessionLocal = salary_test_environment
    with SessionLocal() as db:
        user = User(
            first_name="Transfer", last_name="Owner",
            email=f"run-transfer-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash",
        )
        db.add(user)
        db.flush()
        receipt = SalaryReceipt(
            user_id=user.id, provider="paystack", provider_reference="PAY-RUN-TRANSFER",
            provider_transaction_id="txn-run-transfer",
            provider_verified_at=datetime.now(timezone.utc), amount_kobo=120000,
            currency="NGN", status="pending",
        )
        beneficiary = Beneficiary(
            user_id=user.id, name="Rent", category="Housing", bank_name="Test Bank",
            bank_code="001", account_name="Landlord", account_number_last4="1234",
            recipient_code=f"RCP_{uuid.uuid4().hex}",
        )
        db.add_all([receipt, beneficiary])
        db.flush()
        db.add(SplitRule(
            user_id=user.id,
            destination_type="beneficiary",
            destination_id=beneficiary.id,
            allocation_type="fixed",
            value=40000,
            priority=1,
            status="active",
        ))
        db.commit()
        receipt_id = receipt.id
        token = create_access_token(user.id)

    initiations = []

    def uncertain_initiation(**kwargs):
        initiations.append(kwargs)
        raise PaystackTransferUncertain("provider outcome is uncertain")

    monkeypatch.setattr(
        "app.services.allocation_fulfillment.initiate_transfer",
        uncertain_initiation,
    )
    monkeypatch.setattr(
        "app.services.allocation_fulfillment.verify_transfer",
        lambda _reference: (_ for _ in ()).throw(PaystackAPIError("unavailable")),
    )
    headers = {"Authorization": f"Bearer {token}"}
    endpoint = f"/api/v1/salary/receipts/{receipt_id}/run-now"
    first = client.post(endpoint, headers=headers)
    repeated = client.post(endpoint, headers=headers)

    assert first.status_code == 200
    assert first.json()["transfer_statuses"] == ["uncertain"]
    assert repeated.status_code == 200
    assert repeated.json()["status"] == "already_processed"
    assert len(initiations) == 1
    with SessionLocal() as db:
        transfer = db.query(BeneficiaryTransfer).one()
        allocation = db.query(SalaryAllocation).one()
        reserve = db.query(LedgerTransaction).filter_by(
            idempotency_key=f"salary-beneficiary-reserve:{allocation.id}"
        ).one()
        assert transfer.status == "uncertain"
        assert allocation.fulfillment_status == "uncertain"
        assert reserve.status == "posted"


@pytest.mark.parametrize("competing_action", ["run_now", "webhook", "admin_reprocess"])
def test_concurrent_run_now_and_existing_processor_create_one_execution(
    tmp_path,
    monkeypatch,
    competing_action,
):
    database_path = tmp_path / "concurrent-run-now.sqlite"
    engine = create_engine(
        f"sqlite:///{database_path}",
        connect_args={"check_same_thread": False, "timeout": 10},
    )
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    secret = "test-paystack-secret"
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", secret)
    monkeypatch.setattr(
        "app.api.paystack_webhook.verify_transaction",
        lambda reference: {
            "status": "success", "reference": reference, "amount": 120000,
            "currency": "NGN", "id": 777,
        },
    )
    with TestingSessionLocal() as db:
        user = User(
            first_name="Concurrent", last_name="Run",
            email=f"concurrent-run-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash",
        )
        admin = User(
            first_name="Concurrent", last_name="Admin",
            email=f"concurrent-admin-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash",
            role="admin",
        )
        db.add_all([user, admin])
        db.flush()
        receipt = SalaryReceipt(
            user_id=user.id, provider="paystack", provider_reference="PAY-RUN-RACE",
            provider_transaction_id="777", provider_verified_at=datetime.now(timezone.utc),
            amount_kobo=120000, currency="NGN", status="pending",
        )
        db.add(receipt)
        db.commit()
        receipt_id = receipt.id
        token = create_access_token(user.id)
        admin_token = create_access_token(admin.id)

    try:
        headers = {"Authorization": f"Bearer {token}"}
        admin_headers = {"Authorization": f"Bearer {admin_token}"}

        def submit_action(client, action):
            if action == "run_now":
                return client.post(
                    f"/api/v1/salary/receipts/{receipt_id}/run-now",
                    headers=headers,
                )
            if action == "webhook":
                return post_salary_webhook(
                    client, secret, "PAY-RUN-RACE", 777
                )
            return client.post(
                f"/api/v1/salary/admin/receipts/{receipt_id}/reprocess",
                headers=admin_headers,
            )

        with TestClient(app) as client_one, TestClient(app) as client_two:
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(submit_action, client_one, "run_now")
                second = pool.submit(submit_action, client_two, competing_action)
                responses = [first.result(), second.result()]
            assert all(response.status_code in {200, 503} for response in responses)
            for index, response in enumerate(responses):
                if response.status_code == 503:
                    retry = submit_action(
                        client_one if index == 0 else client_two,
                        "run_now" if index == 0 else competing_action,
                    )
                    assert retry.status_code == 200
        with TestingSessionLocal() as db:
            assert db.get(SalaryReceipt, receipt_id).status == "received"
            assert db.query(SalaryAllocationExecution).filter_by(
                salary_receipt_id=receipt_id
            ).count() == 1
            assert db.query(LedgerTransaction).filter_by(
                idempotency_key=f"salary-receipt:{receipt_id}"
            ).count() == 1
            assert db.query(LedgerEntry).count() == 2
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def test_run_now_database_error_is_retryable_without_partial_processing(
    salary_test_environment,
    monkeypatch,
):
    client, SessionLocal = salary_test_environment
    with SessionLocal() as db:
        user = User(
            first_name="Database", last_name="Failure",
            email=f"run-db-failure-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash",
        )
        db.add(user)
        db.flush()
        receipt = SalaryReceipt(
            user_id=user.id, provider="paystack", provider_reference="PAY-RUN-DB-FAIL",
            provider_transaction_id="txn-run-db-fail",
            provider_verified_at=datetime.now(timezone.utc), amount_kobo=120000,
            currency="NGN", status="pending",
        )
        db.add(receipt)
        db.commit()
        receipt_id = receipt.id
        token = create_access_token(user.id)

    def fail_processing(*args, **kwargs):
        raise OperationalError("process", {}, RuntimeError("database unavailable"))

    monkeypatch.setattr("app.api.salary.process_confirmed_salary", fail_processing)
    response = client.post(
        f"/api/v1/salary/receipts/{receipt_id}/run-now",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 503
    with SessionLocal() as db:
        assert db.get(SalaryReceipt, receipt_id).status == "pending"
        assert db.query(LedgerTransaction).count() == 0
        assert db.query(SalaryAllocationExecution).count() == 0


def test_only_admin_can_reprocess_verified_pending_receipts(
    salary_test_environment,
):
    client, SessionLocal = salary_test_environment
    with SessionLocal() as db:
        user = User(
            first_name="Receipt", last_name="Owner",
            email=f"receipt-owner-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash",
            role="user",
        )
        db.add(user)
        db.flush()
        receipt = SalaryReceipt(
            user_id=user.id,
            provider="paystack",
            provider_reference="PAY-ADMIN-AUTH",
            provider_transaction_id="txn-admin-auth",
            provider_verified_at=datetime.now(timezone.utc),
            amount_kobo=120000,
            currency="NGN",
            status="pending",
        )
        db.add(receipt)
        db.commit()
        receipt_id = receipt.id
        token = create_access_token(user.id)

    response = client.post(
        f"/api/v1/salary/admin/receipts/{receipt_id}/reprocess",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 403
    with SessionLocal() as db:
        assert db.get(SalaryReceipt, receipt_id).status == "pending"
        assert db.query(LedgerTransaction).count() == 0


def test_admin_recovers_verified_receipt_after_rule_correction_once(
    salary_test_environment,
    monkeypatch,
):
    client, SessionLocal = salary_test_environment
    with SessionLocal() as db:
        owner = User(
            first_name="Receipt", last_name="Owner",
            email=f"recovery-owner-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash",
        )
        admin = User(
            first_name="System", last_name="Admin",
            email=f"admin-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash",
            role="admin",
        )
        db.add_all([owner, admin])
        db.flush()
        receipt = SalaryReceipt(
            user_id=owner.id,
            provider="paystack",
            provider_reference="PAY-ADMIN-RECOVERY",
            provider_transaction_id="txn-admin-recovery",
            provider_verified_at=datetime.now(timezone.utc),
            amount_kobo=120000,
            currency="NGN",
            status="pending",
        )
        wallet = Wallet(user_id=owner.id, name="Recovery wallet", category="Savings")
        db.add_all([receipt, wallet])
        db.flush()
        rule = SplitRule(
            user_id=owner.id,
            destination_type="wallets",
            destination_id=uuid.uuid4(),
            allocation_type="fixed",
            value=50000,
            priority=1,
            status="active",
        )
        db.add(rule)
        db.commit()
        receipt_id = receipt.id
        rule_id = rule.id
        wallet_id = wallet.id
        admin_token = create_access_token(admin.id)

    def unexpected_provider_call(*args, **kwargs):
        raise AssertionError("Recovery must not call the payment provider.")

    monkeypatch.setattr(
        "app.api.paystack_webhook.verify_transaction",
        unexpected_provider_call,
    )
    headers = {"Authorization": f"Bearer {admin_token}"}
    endpoint = f"/api/v1/salary/admin/receipts/{receipt_id}/reprocess"
    rejected = client.post(endpoint, headers=headers)
    assert rejected.status_code == 409
    with SessionLocal() as db:
        assert db.get(SalaryReceipt, receipt_id).status == "pending"
        assert db.query(LedgerTransaction).count() == 0
        assert db.query(SalaryAllocationExecution).filter_by(
            salary_receipt_id=receipt_id
        ).count() == 0
        failed_audit = db.query(SalaryReceiptRecoveryAudit).filter_by(
            salary_receipt_id=receipt_id
        ).one()
        assert failed_audit.admin_user_id == admin.id
        assert failed_audit.status == "failed"
        assert failed_audit.failure_code == "invalid_recovery_state"
        assert failed_audit.completed_at is not None

        rule = db.get(SplitRule, rule_id)
        rule.destination_type = "wallet"
        rule.destination_id = wallet_id
        db.commit()

    recovered = client.post(endpoint, headers=headers)
    assert recovered.status_code == 200
    assert recovered.json()["status"] == "success"
    duplicate = client.post(endpoint, headers=headers)
    assert duplicate.status_code == 200
    assert duplicate.json()["status"] == "duplicate"

    with SessionLocal() as db:
        assert db.get(SalaryReceipt, receipt_id).status == "received"
        assert db.query(LedgerTransaction).filter_by(
            idempotency_key=f"salary-receipt:{receipt_id}"
        ).count() == 1
        assert db.query(LedgerEntry).count() == 4
        wallet_allocation = db.query(SalaryAllocation).one()
        assert wallet_allocation.fulfillment_status == "success"
        assert db.query(LedgerTransaction).filter_by(
            idempotency_key=f"salary-wallet-allocation:{wallet_allocation.id}"
        ).count() == 1
        assert db.query(SalaryAllocationExecution).filter_by(
            salary_receipt_id=receipt_id
        ).count() == 1
        assert db.query(SalaryAllocation).count() == 1
        audits = db.query(SalaryReceiptRecoveryAudit).filter_by(
            salary_receipt_id=receipt_id
        ).all()
        assert len(audits) == 3
        assert {audit.status for audit in audits} == {
            "failed", "succeeded", "duplicate"
        }
        assert all(audit.admin_user_id == admin.id for audit in audits)


def test_signed_webhook_failure_can_be_recovered_and_audited_end_to_end(
    salary_test_environment,
    monkeypatch,
):
    client, SessionLocal = salary_test_environment
    secret = "test-paystack-secret"
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", secret)

    with SessionLocal() as db:
        owner = User(
            first_name="Webhook", last_name="Owner",
            email=f"webhook-owner-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash",
        )
        admin = User(
            first_name="Recovery", last_name="Admin",
            email=f"recovery-admin-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash",
            role="admin",
        )
        db.add_all([owner, admin])
        db.flush()
        receipt = SalaryReceipt(
            user_id=owner.id,
            provider="paystack",
            provider_reference="PAY-INTEGRATION-RECOVERY",
            amount_kobo=180000,
            currency="NGN",
            status="pending",
        )
        wallet = Wallet(
            user_id=owner.id,
            name="Emergency",
            category="Emergency",
        )
        db.add_all([receipt, wallet])
        db.flush()
        rule = SplitRule(
            user_id=owner.id,
            destination_type="wallets",
            destination_id=uuid.uuid4(),
            allocation_type="percentage",
            value=25,
            priority=1,
            status="active",
        )
        db.add(rule)
        db.commit()
        receipt_id = receipt.id
        rule_id = rule.id
        wallet_id = wallet.id
        admin_token = create_access_token(admin.id)
        admin_id = admin.id

    monkeypatch.setattr(
        "app.api.paystack_webhook.verify_transaction",
        lambda reference: {
            "status": "success",
            "reference": reference,
            "amount": 180000,
            "currency": "NGN",
            "id": 87654321,
        },
    )
    webhook_failure = post_salary_webhook(
        client, secret, "PAY-INTEGRATION-RECOVERY", 87654321
    )
    assert webhook_failure.status_code == 409

    with SessionLocal() as db:
        receipt = db.get(SalaryReceipt, receipt_id)
        assert receipt.status == "pending"
        assert receipt.provider_transaction_id == "87654321"
        assert receipt.provider_verified_at is not None
        assert db.query(LedgerTransaction).count() == 0
        assert db.query(LedgerEntry).count() == 0
        assert db.query(SalaryAllocationExecution).filter_by(
            salary_receipt_id=receipt_id
        ).count() == 0
        assert db.query(SalaryAllocation).count() == 0
        assert db.query(WebhookEvent).filter_by(
            provider="paystack",
            event_id="PAY-INTEGRATION-RECOVERY",
        ).count() == 0

        rule = db.get(SplitRule, rule_id)
        rule.destination_type = "wallet"
        rule.destination_id = wallet_id
        db.commit()

    endpoint = f"/api/v1/salary/admin/receipts/{receipt_id}/reprocess"
    headers = {"Authorization": f"Bearer {admin_token}"}
    recovered = client.post(endpoint, headers=headers)
    assert recovered.status_code == 200
    repeated = client.post(endpoint, headers=headers)
    assert repeated.status_code == 200
    assert repeated.json()["status"] == "duplicate"

    with SessionLocal() as db:
        receipt = db.get(SalaryReceipt, receipt_id)
        assert receipt.status == "received"
        assert db.query(LedgerTransaction).filter_by(
            idempotency_key=f"salary-receipt:{receipt_id}"
        ).count() == 1
        transaction = db.query(LedgerTransaction).filter_by(
            idempotency_key=f"salary-receipt:{receipt_id}"
        ).one()
        assert db.query(LedgerEntry).filter_by(
            transaction_id=transaction.id
        ).count() == 2
        assert db.query(SalaryAllocationExecution).filter_by(
            salary_receipt_id=receipt_id
        ).count() == 1
        assert db.query(SalaryAllocation).count() == 1
        event = db.query(WebhookEvent).filter_by(
            provider="paystack",
            event_id="PAY-INTEGRATION-RECOVERY",
        ).one()
        assert event.status == "processed"
        audits = db.query(SalaryReceiptRecoveryAudit).filter_by(
            salary_receipt_id=receipt_id
        ).all()
        assert len(audits) == 2
        assert {audit.status for audit in audits} == {"succeeded", "duplicate"}
        assert {audit.admin_user_id for audit in audits} == {admin_id}


def create_pending_receipt(SessionLocal, reference="PAY-RETRY"):
    with SessionLocal() as db:
        user = User(
            first_name="Retry", last_name="Tester",
            email=f"retry-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash",
        )
        db.add(user)
        db.flush()
        receipt = SalaryReceipt(
            user_id=user.id, provider="paystack", provider_reference=reference,
            amount_kobo=120000, currency="NGN", status="pending",
        )
        db.add(receipt)
        db.commit()
        return user.id, receipt.id


def post_salary_webhook(client, secret, reference, transaction_id):
    payload = {
        "event": "charge.success",
        "data": {"reference": reference, "id": transaction_id},
    }
    body = json.dumps(payload).encode("utf-8")
    signature = hmac.new(secret.encode("utf-8"), body, hashlib.sha512).hexdigest()
    return client.post(
        "/api/v1/webhooks/paystack",
        content=body,
        headers={"x-paystack-signature": signature, "content-type": "application/json"},
    )


def create_reconciliation_case(SessionLocal, *, receipt_status="pending", transaction_id=None):
    with SessionLocal() as db:
        owner = User(
            first_name="Reconcile", last_name="Owner",
            email=f"reconcile-owner-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash",
        )
        admin = User(
            first_name="Reconcile", last_name="Admin",
            email=f"reconcile-admin-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash", role="admin",
        )
        db.add_all([owner, admin])
        db.flush()
        receipt = SalaryReceipt(
            user_id=owner.id,
            provider="paystack",
            provider_reference=f"PAY-RECON-{uuid.uuid4().hex}",
            provider_transaction_id=transaction_id,
            amount_kobo=120000,
            currency="NGN",
            status=receipt_status,
        )
        db.add(receipt)
        db.commit()
        return (
            receipt.id,
            receipt.provider_reference,
            create_access_token(admin.id),
            create_access_token(owner.id),
            admin.id,
        )


def test_admin_reconciles_successful_paystack_receipt_once(
    salary_test_environment, monkeypatch,
):
    client, SessionLocal = salary_test_environment
    receipt_id, reference, admin_token, _, admin_id = create_reconciliation_case(SessionLocal)
    calls = []
    monkeypatch.setattr("app.api.salary.verify_transaction", lambda ref: (
        calls.append(ref) or {
            "status": "success", "reference": ref, "amount": 120000,
            "currency": "NGN", "id": 8123,
        }
    ))

    endpoint = f"/api/v1/salary/admin/receipts/{receipt_id}/reconcile"
    headers = {"Authorization": f"Bearer {admin_token}"}
    response = client.post(endpoint, headers=headers)

    assert response.status_code == 200
    assert response.json()["status"] == "success"
    assert calls == [reference]
    with SessionLocal() as db:
        receipt = db.get(SalaryReceipt, receipt_id)
        assert receipt.status == "received"
        assert receipt.provider_transaction_id == "8123"
        assert receipt.provider_verified_at is not None
        assert db.query(LedgerTransaction).filter_by(
            idempotency_key=f"salary-receipt:{receipt_id}"
        ).count() == 1
        assert db.query(LedgerEntry).count() == 2
        assert db.query(SalaryAllocationExecution).filter_by(
            salary_receipt_id=receipt_id
        ).count() == 1
        audit = db.query(SalaryReceiptRecoveryAudit).one()
        assert audit.admin_user_id == admin_id
        assert audit.status == "succeeded"
        assert db.query(WebhookEvent).filter_by(
            provider="paystack", event_id=reference, status="processed"
        ).count() == 1


@pytest.mark.parametrize("provider_status", ["failed", "abandoned"])
def test_admin_reconciliation_records_only_verified_terminal_failure(
    salary_test_environment, monkeypatch, provider_status,
):
    client, SessionLocal = salary_test_environment
    receipt_id, reference, admin_token, owner_token, admin_id = create_reconciliation_case(SessionLocal)
    monkeypatch.setattr("app.api.salary.verify_transaction", lambda ref: {
        "status": provider_status, "reference": ref, "amount": 120000,
        "currency": "NGN", "id": 8124,
    })

    headers = {"Authorization": f"Bearer {admin_token}"}
    response = client.post(
        f"/api/v1/salary/admin/receipts/{receipt_id}/reconcile", headers=headers
    )

    assert response.status_code == 200
    assert response.json()["status"] == "failed"
    with SessionLocal() as db:
        assert db.get(SalaryReceipt, receipt_id).status == "failed"
        assert db.query(LedgerTransaction).count() == 0
        assert db.query(LedgerEntry).count() == 0
        audit = db.query(SalaryReceiptRecoveryAudit).one()
        assert audit.admin_user_id == admin_id
        assert audit.status == "failed"
        assert audit.failure_code == "verified_terminal_payment_failure"
    assert client.get(
        "/api/v1/salary/receipts?status=failed",
        headers={"Authorization": f"Bearer {owner_token}"},
    ).json()["total"] == 1


@pytest.mark.parametrize("provider_status", ["pending", "processing"])
def test_admin_reconciliation_keeps_nonterminal_payment_pending(
    salary_test_environment, monkeypatch, provider_status,
):
    client, SessionLocal = salary_test_environment
    receipt_id, reference, admin_token, _, _ = create_reconciliation_case(SessionLocal)
    monkeypatch.setattr("app.api.salary.verify_transaction", lambda ref: {
        "status": provider_status, "reference": ref, "amount": 120000,
        "currency": "NGN", "id": 8125,
    })

    response = client.post(
        f"/api/v1/salary/admin/receipts/{receipt_id}/reconcile",
        headers={"Authorization": f"Bearer {admin_token}"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "pending"
    with SessionLocal() as db:
        assert db.get(SalaryReceipt, receipt_id).status == "pending"
        assert db.get(SalaryReceipt, receipt_id).provider_transaction_id is None
        assert db.query(LedgerTransaction).count() == 0
        audit = db.query(SalaryReceiptRecoveryAudit).one()
        assert audit.status == "failed"
        assert audit.failure_code == "provider_pending"


def test_admin_reconciliation_timeout_is_retryable_and_does_not_fail_receipt(
    salary_test_environment, monkeypatch,
):
    client, SessionLocal = salary_test_environment
    receipt_id, _, admin_token, _, _ = create_reconciliation_case(SessionLocal)

    def provider_timeout(_reference):
        raise PaystackAPIError("simulated timeout")

    monkeypatch.setattr("app.api.salary.verify_transaction", provider_timeout)
    response = client.post(
        f"/api/v1/salary/admin/receipts/{receipt_id}/reconcile",
        headers={"Authorization": f"Bearer {admin_token}"},
    )

    assert response.status_code == 503
    assert "retry" in response.json()["detail"].lower()
    with SessionLocal() as db:
        assert db.get(SalaryReceipt, receipt_id).status == "pending"
        assert db.query(LedgerTransaction).count() == 0
        assert db.query(SalaryReceiptRecoveryAudit).one().failure_code == "provider_unavailable"


@pytest.mark.parametrize("verified", [
    None,
    {"status": "success", "reference": "PAY-INCOMPLETE", "amount": 120000, "currency": "NGN"},
    {"status": "settling", "reference": "PAY-UNCERTAIN", "amount": 120000,
     "currency": "NGN", "id": "uncertain-transaction"},
])
def test_malformed_or_unrecognized_provider_outcome_remains_retryable(
    salary_test_environment, monkeypatch, verified,
):
    client, SessionLocal = salary_test_environment
    receipt_id, reference, admin_token, _, _ = create_reconciliation_case(SessionLocal)
    result = dict(verified) if isinstance(verified, dict) else verified
    if result is not None:
        result["reference"] = reference
    monkeypatch.setattr("app.api.salary.verify_transaction", lambda _ref: result)

    response = client.post(
        f"/api/v1/salary/admin/receipts/{receipt_id}/reconcile",
        headers={"Authorization": f"Bearer {admin_token}"},
    )

    assert response.status_code == 503
    assert "retry" in response.json()["detail"].lower()
    with SessionLocal() as db:
        assert db.get(SalaryReceipt, receipt_id).status == "pending"
        assert db.query(LedgerTransaction).count() == 0
        assert db.query(LedgerEntry).count() == 0


@pytest.mark.parametrize("field,value", [
    ("reference", "PAY-WRONG-REFERENCE"),
    ("amount", 119999),
    ("currency", "USD"),
    ("id", "different-transaction"),
])
def test_admin_reconciliation_rejects_mismatched_verification(
    salary_test_environment, monkeypatch, field, value,
):
    client, SessionLocal = salary_test_environment
    prior_id = "stored-transaction" if field == "id" else None
    receipt_id, reference, admin_token, _, _ = create_reconciliation_case(
        SessionLocal, transaction_id=prior_id
    )
    verified = {
        "status": "success", "reference": reference, "amount": 120000,
        "currency": "NGN", "id": prior_id or "verified-transaction",
    }
    verified[field] = value
    monkeypatch.setattr("app.api.salary.verify_transaction", lambda _ref: verified)

    response = client.post(
        f"/api/v1/salary/admin/receipts/{receipt_id}/reconcile",
        headers={"Authorization": f"Bearer {admin_token}"},
    )

    assert response.status_code == 409
    with SessionLocal() as db:
        assert db.get(SalaryReceipt, receipt_id).status == "pending"
        assert db.query(LedgerTransaction).count() == 0
        assert db.query(LedgerEntry).count() == 0
        assert db.query(SalaryReceiptRecoveryAudit).one().failure_code == "verification_mismatch"


def test_admin_reconciliation_repeated_success_does_not_reverify_or_duplicate(
    salary_test_environment, monkeypatch,
):
    client, SessionLocal = salary_test_environment
    receipt_id, reference, admin_token, _, _ = create_reconciliation_case(SessionLocal)
    calls = []
    monkeypatch.setattr("app.api.salary.verify_transaction", lambda ref: (
        calls.append(ref) or {
            "status": "success", "reference": ref, "amount": 120000,
            "currency": "NGN", "id": 8126,
        }
    ))
    headers = {"Authorization": f"Bearer {admin_token}"}
    endpoint = f"/api/v1/salary/admin/receipts/{receipt_id}/reconcile"

    first = client.post(endpoint, headers=headers)
    second = client.post(endpoint, headers=headers)

    assert first.status_code == second.status_code == 200
    assert first.json()["status"] == "success"
    assert second.json()["status"] == "duplicate"
    assert calls == [reference]
    with SessionLocal() as db:
        assert db.query(LedgerTransaction).filter_by(
            idempotency_key=f"salary-receipt:{receipt_id}"
        ).count() == 1
        assert db.query(SalaryAllocationExecution).filter_by(
            salary_receipt_id=receipt_id
        ).count() == 1
        assert sorted(audit.status for audit in db.query(SalaryReceiptRecoveryAudit).all()) == [
            "duplicate", "succeeded"
        ]


def test_non_admin_cannot_reconcile_salary_receipt(salary_test_environment, monkeypatch):
    client, SessionLocal = salary_test_environment
    receipt_id, _, _, owner_token, _ = create_reconciliation_case(SessionLocal)
    monkeypatch.setattr(
        "app.api.salary.verify_transaction",
        lambda _ref: pytest.fail("Non-admin request must not query Paystack."),
    )

    response = client.post(
        f"/api/v1/salary/admin/receipts/{receipt_id}/reconcile",
        headers={"Authorization": f"Bearer {owner_token}"},
    )

    assert response.status_code == 403
    with SessionLocal() as db:
        assert db.get(SalaryReceipt, receipt_id).status == "pending"
        assert db.query(SalaryReceiptRecoveryAudit).count() == 0


def test_initialization_failed_receipt_is_reconciled_only_by_existing_reference(
    salary_test_environment, monkeypatch,
):
    client, SessionLocal = salary_test_environment
    receipt_id, reference, admin_token, _, _ = create_reconciliation_case(
        SessionLocal, receipt_status="initialization_failed"
    )
    calls = []
    monkeypatch.setattr("app.api.salary.verify_transaction", lambda ref: (
        calls.append(ref) or {
            "status": "pending", "reference": ref, "amount": 120000,
            "currency": "NGN", "id": 8127,
        }
    ))

    response = client.post(
        f"/api/v1/salary/admin/receipts/{receipt_id}/reconcile",
        headers={"Authorization": f"Bearer {admin_token}"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "pending"
    assert calls == [reference]
    with SessionLocal() as db:
        assert db.get(SalaryReceipt, receipt_id).status == "pending"
        assert db.query(LedgerTransaction).count() == 0
