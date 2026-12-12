import hashlib
import hmac
import importlib.util
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.core.security import create_access_token
from app.main import app
from app.models.base import Base
from app.models.beneficiary import Beneficiary
from app.models.beneficiary_transfer import BeneficiaryTransfer
from app.models.ledger import LedgerAccount, LedgerEntry, LedgerTransaction
from app.models.notification_outbox import NotificationOutbox
from app.models.salary_allocation import SalaryAllocation, SalaryAllocationExecution
from app.models.salary_receipt import SalaryReceipt
from app.models.split_rule import SplitRule
from app.models.user import User
from app.models.wallet import Wallet
from app.providers.paystack import (
    PaystackAPIError,
    PaystackTransferRejected,
    PaystackTransferUncertain,
)
from app.providers import paystack as paystack_provider
from app.services.email_service import EmailDeliveryUnavailable
from app.services import allocation_fulfillment as fulfilment
from app.services.allocation_fulfillment import (
    dispatch_or_reconcile_transfer,
    fulfil_wallet_allocation,
    prepare_beneficiary_transfer,
    process_transfer_webhook,
)
from app.services.salary_processing import process_confirmed_salary
from app.services.ledger_service import (
    add_ledger_entry,
    create_ledger_transaction,
    get_account_balance,
    get_or_create_user_account,
    post_ledger_transaction,
)
from app.services.notification_outbox_service import deliver_pending_notifications


@pytest.fixture
def fulfillment_db(monkeypatch):
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    monkeypatch.setenv("SECRET_KEY", "test-only-secret-key")
    monkeypatch.setattr(
        "app.api.paystack_webhook.deliver_pending_notifications",
        lambda *_args: {},
    )
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as client:
        yield SessionLocal, client
    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def make_case(SessionLocal, destination="beneficiary"):
    with SessionLocal() as db:
        user = User(
            first_name="Test", last_name="Owner",
            email=f"fulfillment-{uuid.uuid4().hex}@example.com",
            password_hash="test-hash",
        )
        other = User(
            first_name="Other", last_name="Owner",
            email=f"other-{uuid.uuid4().hex}@example.com",
            password_hash="test-hash",
        )
        db.add_all([user, other])
        db.flush()
        receipt = SalaryReceipt(
            user_id=user.id, provider="paystack", provider_reference=f"PAY-{uuid.uuid4().hex}",
            provider_transaction_id="paystack-payment-id", provider_verified_at=datetime.now(timezone.utc),
            amount_kobo=10_000, currency="NGN", status="received", received_at=datetime.now(timezone.utc),
        )
        wallet = Wallet(user_id=user.id, name="Savings", category="Savings")
        foreign_wallet = Wallet(user_id=other.id, name="Foreign", category="Savings")
        beneficiary = Beneficiary(
            user_id=user.id, name="Recipient", category="Family", bank_name="Test Bank",
            bank_code="001", account_name="Recipient Name", account_number_last4="1234",
            recipient_code="RCP_test_recipient",
        )
        foreign_beneficiary = Beneficiary(
            user_id=other.id, name="Foreign Recipient", category="Family", bank_name="Test Bank",
            bank_code="001", account_name="Other Name", account_number_last4="9999",
            recipient_code="RCP_foreign_recipient",
        )
        db.add_all([receipt, wallet, foreign_wallet, beneficiary, foreign_beneficiary])
        db.flush()
        execution = SalaryAllocationExecution(
            salary_receipt_id=receipt.id, user_id=user.id, salary_kobo=10_000,
            total_allocated_kobo=10_000, remaining_kobo=0, status="ready",
        )
        db.add(execution)
        db.flush()
        dest = beneficiary if destination == "beneficiary" else wallet
        allocation = SalaryAllocation(
            execution_id=execution.id, split_rule_id=uuid.uuid4(),
            destination_type=destination, destination_id=dest.id,
            allocation_type="fixed", priority=1,
            requested_kobo=10_000, available_kobo=10_000, allocated_kobo=10_000,
            status="allocated", fulfillment_status="pending",
        )
        # The allocation FK requires a split rule row.
        rule = SplitRule(
            id=allocation.split_rule_id, user_id=user.id, destination_type=destination,
            destination_id=dest.id, allocation_type="fixed", value=10_000,
            priority=1, status="active",
        )
        db.add(rule)
        db.flush()
        db.add(allocation)
        db.flush()

        collection = get_or_create_user_account(db, user.id, "collection_asset")
        unallocated = get_or_create_user_account(db, user.id, "unallocated_liability")
        salary_journal = create_ledger_transaction(
            db, user.id, "salary_received", idempotency_key=f"salary-receipt:{receipt.id}"
        )
        add_ledger_entry(db, salary_journal.id, collection.id, "debit", receipt.amount_kobo)
        add_ledger_entry(db, salary_journal.id, unallocated.id, "credit", receipt.amount_kobo)
        post_ledger_transaction(db, salary_journal.id)
        db.commit()
        return {
            "user_id": user.id, "other_id": other.id, "receipt_id": receipt.id,
            "user_email": user.email,
            "execution_id": execution.id, "allocation_id": allocation.id,
            "rule_id": rule.id,
            "wallet_id": wallet.id, "foreign_wallet_id": foreign_wallet.id,
            "beneficiary_id": beneficiary.id, "foreign_beneficiary_id": foreign_beneficiary.id,
            "unallocated_id": unallocated.id, "collection_id": collection.id,
        }


def get_transfer(SessionLocal, case):
    with SessionLocal() as db:
        return db.scalar(select(BeneficiaryTransfer).where(
            BeneficiaryTransfer.allocation_id == case["allocation_id"]
        ))


def test_wallet_allocation_credits_owned_wallet_once(fulfillment_db):
    SessionLocal, _ = fulfillment_db
    case = make_case(SessionLocal, destination="wallet")
    with SessionLocal() as db:
        receipt = db.get(SalaryReceipt, case["receipt_id"])
        execution = db.get(SalaryAllocationExecution, case["execution_id"])
        allocation = db.get(SalaryAllocation, case["allocation_id"])
        wallet = db.get(Wallet, case["wallet_id"])
        assert fulfil_wallet_allocation(db, receipt, execution, allocation, wallet)
        db.commit()
        assert not fulfil_wallet_allocation(db, receipt, execution, allocation, wallet)
        db.commit()
        journal = db.scalar(select(LedgerTransaction).where(
            LedgerTransaction.idempotency_key == f"salary-wallet-allocation:{allocation.id}"
        ))
        entries = db.scalars(select(LedgerEntry).where(LedgerEntry.transaction_id == journal.id)).all()
        assert journal.status == "posted"
        assert sum(row.amount_kobo for row in entries if row.entry_type == "debit") == 10_000
        assert sum(row.amount_kobo for row in entries if row.entry_type == "credit") == 10_000
        wallet_account = db.scalar(select(LedgerAccount).where(LedgerAccount.wallet_id == wallet.id))
        assert get_account_balance(db, wallet_account.id) == 10_000
        assert db.scalar(select(func_count()).select_from(LedgerTransaction).where(
            LedgerTransaction.idempotency_key == f"salary-wallet-allocation:{allocation.id}"
        )) == 1
        notification = db.scalar(select(NotificationOutbox).where(
            NotificationOutbox.idempotency_key
            == f"wallet-allocation-completed:{allocation.id}"
        ))
        assert notification.notification_type == "wallet_allocation_completed"
        assert notification.user_id == case["user_id"]
        assert notification.recipient_email == case["user_email"]
        assert notification.message == "NGN 100.00 has been credited to your Savings wallet."
        assert db.query(NotificationOutbox).count() == 1


def test_wallet_allocation_rollback_also_rolls_back_notification(fulfillment_db):
    SessionLocal, _ = fulfillment_db
    case = make_case(SessionLocal, destination="wallet")
    with SessionLocal() as db:
        fulfil_wallet_allocation(
            db,
            db.get(SalaryReceipt, case["receipt_id"]),
            db.get(SalaryAllocationExecution, case["execution_id"]),
            db.get(SalaryAllocation, case["allocation_id"]),
            db.get(Wallet, case["wallet_id"]),
        )
        db.rollback()

    with SessionLocal() as db:
        assert db.query(NotificationOutbox).count() == 0
        assert db.scalar(select(LedgerTransaction).where(
            LedgerTransaction.idempotency_key
            == f"salary-wallet-allocation:{case['allocation_id']}"
        )) is None


def func_count():
    from sqlalchemy import func
    return func.count()


def test_wallet_fulfillment_rejects_foreign_destination(fulfillment_db):
    SessionLocal, _ = fulfillment_db
    case = make_case(SessionLocal, destination="wallet")
    with SessionLocal() as db:
        receipt = db.get(SalaryReceipt, case["receipt_id"])
        execution = db.get(SalaryAllocationExecution, case["execution_id"])
        allocation = db.get(SalaryAllocation, case["allocation_id"])
        foreign_wallet = db.get(Wallet, case["foreign_wallet_id"])
        with pytest.raises(fulfilment.InvalidAllocationDestination):
            fulfil_wallet_allocation(db, receipt, execution, allocation, foreign_wallet)
        assert db.scalar(select(LedgerTransaction).where(
            LedgerTransaction.idempotency_key == f"salary-wallet-allocation:{allocation.id}"
        )) is None


def test_beneficiary_transfer_preparation_rejects_foreign_destination(fulfillment_db):
    SessionLocal, _ = fulfillment_db
    case = make_case(SessionLocal)
    with SessionLocal() as db:
        receipt = db.get(SalaryReceipt, case["receipt_id"])
        execution = db.get(SalaryAllocationExecution, case["execution_id"])
        allocation = db.get(SalaryAllocation, case["allocation_id"])
        foreign = db.get(Beneficiary, case["foreign_beneficiary_id"])
        allocation.destination_id = foreign.id
        with pytest.raises(fulfilment.InvalidAllocationDestination):
            prepare_beneficiary_transfer(db, receipt, execution, allocation, foreign)
        assert db.scalar(select(BeneficiaryTransfer).where(
            BeneficiaryTransfer.allocation_id == allocation.id
        )) is None


@pytest.mark.parametrize("destination", ["wallet", "beneficiary"])
@pytest.mark.parametrize("mismatch", ["execution", "receipt", "allocation", "rule"])
def test_allocation_helpers_reject_cross_row_relationship_mismatches(fulfillment_db, mismatch, destination):
    SessionLocal, _ = fulfillment_db
    case = make_case(SessionLocal, destination=destination)
    with SessionLocal() as db:
        receipt = db.get(SalaryReceipt, case["receipt_id"])
        execution = db.get(SalaryAllocationExecution, case["execution_id"])
        allocation = db.get(SalaryAllocation, case["allocation_id"])
        target = (
            db.get(Wallet, case["wallet_id"])
            if destination == "wallet"
            else db.get(Beneficiary, case["beneficiary_id"])
        )
        if mismatch == "execution":
            execution = SalaryAllocationExecution(
                id=uuid.uuid4(), salary_receipt_id=receipt.id, user_id=receipt.user_id,
                salary_kobo=receipt.amount_kobo, total_allocated_kobo=10_000,
                remaining_kobo=0, status="ready",
            )
        elif mismatch == "receipt":
            receipt = SalaryReceipt(
                id=uuid.uuid4(), user_id=receipt.user_id, provider="paystack",
                provider_reference="different-receipt", amount_kobo=10_000,
                currency="NGN", status="received",
            )
        elif mismatch == "allocation":
            allocation.execution_id = uuid.uuid4()
        else:
            rule = db.get(SplitRule, case["rule_id"])
            rule.user_id = case["other_id"]
            db.commit()

        with pytest.raises(fulfilment.InvalidAllocationDestination):
            if destination == "wallet":
                fulfil_wallet_allocation(db, receipt, execution, allocation, target)
            else:
                prepare_beneficiary_transfer(db, receipt, execution, allocation, target)
        assert db.scalar(select(LedgerTransaction).where(
            LedgerTransaction.idempotency_key == f"salary-wallet-allocation:{case['allocation_id']}"
        )) is None
        assert db.scalar(select(BeneficiaryTransfer).where(
            BeneficiaryTransfer.allocation_id == case["allocation_id"]
        )) is None


def test_salary_processing_persists_beneficiary_transfer_before_provider_call(fulfillment_db):
    SessionLocal, _ = fulfillment_db
    with SessionLocal() as db:
        user = User(
            first_name="Salary", last_name="Owner",
            email=f"salary-beneficiary-{uuid.uuid4().hex}@example.com",
            password_hash="test-hash",
        )
        db.add(user)
        db.flush()
        receipt = SalaryReceipt(
            user_id=user.id, provider="paystack", provider_reference=f"PAY-{uuid.uuid4().hex}",
            amount_kobo=20_000, currency="NGN", status="pending",
            provider_transaction_id="verified-salary-id", provider_verified_at=datetime.now(timezone.utc),
        )
        beneficiary = Beneficiary(
            user_id=user.id, name="Recipient", category="Family", bank_name="Test Bank",
            bank_code="001", account_name="Recipient", account_number_last4="1234",
            recipient_code="RCP_salary_flow",
        )
        db.add_all([receipt, beneficiary])
        db.flush()
        rule = SplitRule(
            user_id=user.id, destination_type="beneficiary", destination_id=beneficiary.id,
            allocation_type="percentage", value=50, priority=1, status="active",
        )
        db.add(rule)
        db.commit()
        receipt_id = receipt.id
        assert process_confirmed_salary(db, receipt_id, {"id": "verified-salary-id"})
        db.commit()
        transfer = db.scalar(select(BeneficiaryTransfer).where(
            BeneficiaryTransfer.salary_receipt_id == receipt_id
        ))
        allocation = db.get(SalaryAllocation, transfer.allocation_id)
        assert receipt.status == "received"
        assert transfer.status == "pending"
        assert transfer.amount_kobo == 10_000
        assert transfer.reference == f"ps-{transfer.allocation_id.hex}"
        assert re.fullmatch(r"[a-z0-9_-]{16,50}", transfer.reference)
        assert 16 <= len(transfer.reference) <= 50
        assert allocation.fulfillment_status == "pending"
        assert db.scalar(select(LedgerTransaction).where(
            LedgerTransaction.idempotency_key == f"salary-beneficiary-reserve:{allocation.id}"
        )).status == "posted"


def test_beneficiary_transfer_is_durable_and_uses_kobo_amount(fulfillment_db, monkeypatch):
    SessionLocal, _ = fulfillment_db
    case = make_case(SessionLocal)
    with SessionLocal() as db:
        receipt = db.get(SalaryReceipt, case["receipt_id"])
        execution = db.get(SalaryAllocationExecution, case["execution_id"])
        allocation = db.get(SalaryAllocation, case["allocation_id"])
        beneficiary = db.get(Beneficiary, case["beneficiary_id"])
        transfer = prepare_beneficiary_transfer(db, receipt, execution, allocation, beneficiary)
        duplicate = prepare_beneficiary_transfer(db, receipt, execution, allocation, beneficiary)
        assert duplicate.id == transfer.id
        db.commit()
        transfer_id = transfer.id
    calls = []

    def fake_initiate(**kwargs):
        calls.append(kwargs)
        return {"reference": kwargs["reference"], "status": "pending", "transfer_code": "TRF_test"}

    monkeypatch.setattr(fulfilment, "initiate_transfer", fake_initiate)
    with SessionLocal() as db:
        assert dispatch_or_reconcile_transfer(db, transfer_id) == "processing"
    assert calls[0]["amount_kobo"] == 10_000
    assert calls[0]["recipient_code"] == "RCP_test_recipient"
    assert calls[0]["reference"] == f"ps-{case['allocation_id'].hex}"
    with SessionLocal() as db:
        transfer = db.get(BeneficiaryTransfer, transfer_id)
        assert transfer.status == "processing"
        assert db.get(SalaryAllocation, case["allocation_id"]).fulfillment_status == "processing"


def test_duplicate_dispatch_verifies_without_second_initiation(fulfillment_db, monkeypatch):
    SessionLocal, _ = fulfillment_db
    case = make_case(SessionLocal)
    with SessionLocal() as db:
        transfer = prepare_beneficiary_transfer(
            db, db.get(SalaryReceipt, case["receipt_id"]),
            db.get(SalaryAllocationExecution, case["execution_id"]),
            db.get(SalaryAllocation, case["allocation_id"]),
            db.get(Beneficiary, case["beneficiary_id"]),
        )
        db.commit()
        transfer_id = transfer.id
    initiations = []
    verifications = []
    monkeypatch.setattr(fulfilment, "initiate_transfer", lambda **kw: (initiations.append(kw) or {"reference": kw["reference"], "status": "pending"}))
    monkeypatch.setattr(fulfilment, "verify_transfer", lambda ref: (verifications.append(ref) or {
        "reference": ref, "amount": 10_000, "currency": "NGN", "status": "pending",
        "recipient": {"recipient_code": "RCP_test_recipient"},
    }))
    with SessionLocal() as db:
        assert dispatch_or_reconcile_transfer(db, transfer_id) == "processing"
    with SessionLocal() as db:
        assert dispatch_or_reconcile_transfer(db, transfer_id) == "processing"
    assert len(initiations) == 1
    assert len(verifications) == 1
    with SessionLocal() as db:
        notifications = db.query(NotificationOutbox).all()
        assert len(notifications) == 1
        assert notifications[0].notification_type == "beneficiary_transfer_processing"
        assert notifications[0].idempotency_key == (
            f"beneficiary-transfer:{transfer_id}:pending:processing"
        )


def test_provider_rejection_remains_uncertain_until_verified_terminal_failure(fulfillment_db, monkeypatch):
    SessionLocal, _ = fulfillment_db
    case = make_case(SessionLocal)
    with SessionLocal() as db:
        transfer = prepare_beneficiary_transfer(
            db, db.get(SalaryReceipt, case["receipt_id"]),
            db.get(SalaryAllocationExecution, case["execution_id"]),
            db.get(SalaryAllocation, case["allocation_id"]),
            db.get(Beneficiary, case["beneficiary_id"]),
        )
        db.commit()
        transfer_id = transfer.id
    monkeypatch.setattr(fulfilment, "initiate_transfer", lambda **kw: (_ for _ in ()).throw(PaystackTransferRejected("rejected")))
    with SessionLocal() as db:
        assert dispatch_or_reconcile_transfer(db, transfer_id) == "uncertain"
        allocation = db.get(SalaryAllocation, case["allocation_id"])
        assert allocation.fulfillment_status == "uncertain"
        assert db.get(BeneficiaryTransfer, transfer_id).status == "uncertain"
        reserve = db.scalar(select(LedgerTransaction).where(
            LedgerTransaction.idempotency_key == f"salary-beneficiary-reserve:{allocation.id}"
        ))
        assert reserve.status == "posted"
        notifications = db.query(NotificationOutbox).all()
        assert {item.notification_type for item in notifications} == {
            "beneficiary_transfer_processing",
            "beneficiary_transfer_uncertain",
        }
        assert not any(
            "was confirmed successful" in item.message.lower()
            for item in notifications
        )
        assert not any(
            item.notification_type == "beneficiary_transfer_failed"
            for item in notifications
        )

    monkeypatch.setattr(
        fulfilment,
        "verify_transfer",
        lambda _reference: (_ for _ in ()).throw(PaystackAPIError("unavailable")),
    )
    with SessionLocal() as db:
        assert dispatch_or_reconcile_transfer(db, transfer_id) == "uncertain"
    with SessionLocal() as db:
        assert db.query(NotificationOutbox).count() == 2

    monkeypatch.setattr(fulfilment, "verify_transfer", lambda ref: {
        "reference": ref, "amount": 10_000, "currency": "NGN", "status": "failed",
        "recipient": {"recipient_code": "RCP_test_recipient"},
    })
    with SessionLocal() as db:
        assert dispatch_or_reconcile_transfer(db, transfer_id) == "failed"
        assert db.get(SalaryAllocation, case["allocation_id"]).fulfillment_status == "failed"
        reserve = db.scalar(select(LedgerTransaction).where(
            LedgerTransaction.idempotency_key == f"salary-beneficiary-reserve:{case['allocation_id']}"
        ))
        assert reserve.status == "reversed"
        notifications = db.query(NotificationOutbox).all()
        assert {item.notification_type for item in notifications} == {
            "beneficiary_transfer_processing",
            "beneficiary_transfer_uncertain",
            "beneficiary_transfer_failed",
        }
        assert next(
            item for item in notifications
            if item.notification_type == "beneficiary_transfer_failed"
        ).idempotency_key == (
            f"beneficiary-transfer:{transfer_id}:uncertain:failed"
        )
        assert not any(
            item.notification_type == "beneficiary_transfer_failed"
            for item in notifications
            if item.idempotency_key.endswith(":pending:processing")
        )


@pytest.mark.parametrize(
    "status_code",
    [401, 403, 404, 408, 409, 429, 500, 501, 502, 503, 504],
)
def test_uncertain_paystack_http_responses_are_uncertain(monkeypatch, status_code):
    monkeypatch.setattr(paystack_provider, "get_paystack_headers", lambda: {})
    response = httpx.Response(status_code, request=httpx.Request("POST", "https://sandbox.invalid"))
    monkeypatch.setattr(paystack_provider.httpx, "post", lambda *a, **kw: response)
    with pytest.raises(paystack_provider.PaystackTransferUncertain):
        paystack_provider.initiate_transfer(100, "RCP_test", "ps-" + "a" * 32)


@pytest.mark.parametrize("status_code", [400, 422])
def test_definitive_paystack_http_rejections_are_classified(monkeypatch, status_code):
    monkeypatch.setattr(paystack_provider, "get_paystack_headers", lambda: {})
    response = httpx.Response(status_code, request=httpx.Request("POST", "https://sandbox.invalid"))
    monkeypatch.setattr(paystack_provider.httpx, "post", lambda *a, **kw: response)
    with pytest.raises(PaystackTransferRejected):
        paystack_provider.initiate_transfer(100, "RCP_test", "ps-" + "a" * 32)


def test_paystack_transfer_network_error_is_uncertain(monkeypatch):
    monkeypatch.setattr(paystack_provider, "get_paystack_headers", lambda: {})

    def raise_network_error(*args, **kwargs):
        raise httpx.RequestError(
            "network timeout",
            request=httpx.Request("POST", "https://sandbox.invalid"),
        )

    monkeypatch.setattr(paystack_provider.httpx, "post", raise_network_error)
    with pytest.raises(PaystackTransferUncertain):
        paystack_provider.initiate_transfer(100, "RCP_test", "ps-" + "a" * 32)


@pytest.mark.parametrize("reference", ["PS-" + "a" * 32, "ps-short", "ps-" + "a" * 48, "ps-bad!" + "a" * 30])
def test_transfer_reference_rejects_invalid_paystack_format(monkeypatch, reference):
    monkeypatch.setattr(paystack_provider, "get_paystack_headers", lambda: {})
    with pytest.raises(PaystackTransferRejected):
        paystack_provider.initiate_transfer(100, "RCP_test", reference)


@pytest.mark.parametrize("recipient", [None, {}, {"recipient_code": "RCP_foreign_recipient"}])
def test_missing_or_mismatched_verified_recipient_never_succeeds(fulfillment_db, monkeypatch, recipient):
    SessionLocal, _ = fulfillment_db
    case = make_case(SessionLocal)
    with SessionLocal() as db:
        transfer = prepare_beneficiary_transfer(
            db, db.get(SalaryReceipt, case["receipt_id"]),
            db.get(SalaryAllocationExecution, case["execution_id"]),
            db.get(SalaryAllocation, case["allocation_id"]),
            db.get(Beneficiary, case["beneficiary_id"]),
        )
        db.commit()
        transfer_id, reference = transfer.id, transfer.reference
    monkeypatch.setattr(fulfilment, "initiate_transfer", lambda **kw: {"reference": kw["reference"], "status": "pending"})
    with SessionLocal() as db:
        assert dispatch_or_reconcile_transfer(db, transfer_id) == "processing"
    verified = {"reference": reference, "amount": 10_000, "currency": "NGN", "status": "success", "recipient": recipient}
    with SessionLocal() as db:
        with pytest.raises(ValueError, match="does not match"):
            process_transfer_webhook(db, "transfer.success", reference, verified)
    with SessionLocal() as db:
        assert db.get(BeneficiaryTransfer, transfer_id).status == "processing"
        assert db.get(SalaryAllocation, case["allocation_id"]).fulfillment_status == "processing"
        assert db.scalar(select(LedgerTransaction).where(
            LedgerTransaction.idempotency_key == f"salary-beneficiary-settlement:{transfer_id}"
        )) is None


def test_ledger_sqlite_triggers_block_posted_mutation_and_allow_reversal(fulfillment_db):
    SessionLocal, _ = fulfillment_db
    case = make_case(SessionLocal, destination="wallet")
    with SessionLocal() as db:
        wallet = db.get(Wallet, case["wallet_id"])
        assert fulfil_wallet_allocation(
            db, db.get(SalaryReceipt, case["receipt_id"]),
            db.get(SalaryAllocationExecution, case["execution_id"]),
            db.get(SalaryAllocation, case["allocation_id"]), wallet,
        )
        db.commit()
        journal = db.scalar(select(LedgerTransaction).where(
            LedgerTransaction.idempotency_key == f"salary-wallet-allocation:{case['allocation_id']}"
        ))
        entry = db.scalar(select(LedgerEntry).where(LedgerEntry.transaction_id == journal.id))
        entry.amount_kobo = entry.amount_kobo + 1
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()
        entry = db.scalar(select(LedgerEntry).where(LedgerEntry.transaction_id == journal.id))
        db.delete(entry)
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()
        journal = db.get(LedgerTransaction, journal.id)
        journal.description = "tampered"
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()
        journal = db.get(LedgerTransaction, journal.id)
        db.delete(journal)
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()
        journal = db.get(LedgerTransaction, journal.id)
        from app.services.ledger_service import reverse_ledger_transaction
        reversal = reverse_ledger_transaction(db, journal.id)
        db.commit()
        assert reversal.status == "posted"


def test_fulfillment_rejects_conflicting_existing_idempotent_journal(fulfillment_db):
    SessionLocal, _ = fulfillment_db
    case = make_case(SessionLocal, destination="wallet")
    with SessionLocal() as db:
        receipt = db.get(SalaryReceipt, case["receipt_id"])
        execution = db.get(SalaryAllocationExecution, case["execution_id"])
        allocation = db.get(SalaryAllocation, case["allocation_id"])
        wallet = db.get(Wallet, case["wallet_id"])
        unallocated = get_or_create_user_account(db, receipt.user_id, "unallocated_liability")
        other = get_or_create_user_account(db, receipt.user_id, "collection_asset")
        transaction = create_ledger_transaction(
            db, receipt.user_id, "salary_wallet_allocation",
            idempotency_key=f"salary-wallet-allocation:{allocation.id}",
        )
        add_ledger_entry(db, transaction.id, unallocated.id, "debit", 9_999)
        add_ledger_entry(db, transaction.id, other.id, "credit", 9_999)
        post_ledger_transaction(db, transaction.id)
        db.commit()
        with pytest.raises(ValueError, match="does not match"):
            fulfil_wallet_allocation(db, receipt, execution, allocation, wallet)
        assert allocation.fulfillment_status == "pending"


def test_downgrade_preflight_refuses_operational_records_before_drops(monkeypatch):
    from sqlalchemy import text
    from sqlalchemy import create_engine as sqlalchemy_create_engine
    from alembic import op

    module_path = Path(__file__).parents[1] / "migrations" / "versions" / "f61b8c2d903e_add_allocation_fulfilment.py"
    spec = importlib.util.spec_from_file_location("allocation_fulfilment_migration_test", module_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sqlalchemy_create_engine("sqlite://")
    connection = engine.connect()
    connection.execute(text("CREATE TABLE beneficiary_transfers (id integer primary key)"))
    connection.execute(text("CREATE TABLE salary_allocations (id integer primary key, fulfillment_status text)"))
    connection.execute(text("INSERT INTO beneficiary_transfers (id) VALUES (1)"))
    connection.commit()
    monkeypatch.setattr(op, "get_bind", lambda: connection)
    dropped = []
    for name in ("drop_index", "drop_table", "drop_constraint", "drop_column"):
        monkeypatch.setattr(op, name, lambda *a, _name=name, **kw: dropped.append(_name))
    with pytest.raises(RuntimeError, match="Refusing to downgrade"):
        migration.downgrade()
    assert dropped == []
    connection.close()
    engine.dispose()


def test_downgrade_preflight_allows_empty_operational_tables(monkeypatch):
    from sqlalchemy import text, create_engine as sqlalchemy_create_engine
    from alembic import op

    module_path = Path(__file__).parents[1] / "migrations" / "versions" / "f61b8c2d903e_add_allocation_fulfilment.py"
    spec = importlib.util.spec_from_file_location("allocation_fulfilment_empty_migration_test", module_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sqlalchemy_create_engine("sqlite://")
    connection = engine.connect()
    connection.execute(text("CREATE TABLE beneficiary_transfers (id integer primary key)"))
    connection.execute(text("CREATE TABLE salary_allocations (id integer primary key, fulfillment_status text)"))
    connection.commit()
    monkeypatch.setattr(op, "get_bind", lambda: connection)
    dropped = []
    for name in ("drop_index", "drop_table", "drop_constraint", "drop_column"):
        monkeypatch.setattr(op, name, lambda *a, _name=name, **kw: dropped.append(_name))
    migration.downgrade()
    assert len(dropped) == 7
    connection.close()
    engine.dispose()


def test_timeout_becomes_uncertain_and_is_never_resubmitted(fulfillment_db, monkeypatch):
    SessionLocal, _ = fulfillment_db
    case = make_case(SessionLocal)
    with SessionLocal() as db:
        transfer = prepare_beneficiary_transfer(
            db, db.get(SalaryReceipt, case["receipt_id"]),
            db.get(SalaryAllocationExecution, case["execution_id"]),
            db.get(SalaryAllocation, case["allocation_id"]),
            db.get(Beneficiary, case["beneficiary_id"]),
        )
        db.commit()
        transfer_id = transfer.id
    initiations, verifications = [], []
    monkeypatch.setattr(fulfilment, "initiate_transfer", lambda **kw: (initiations.append(kw) or (_ for _ in ()).throw(PaystackTransferUncertain("timeout"))))
    monkeypatch.setattr(fulfilment, "verify_transfer", lambda ref: (verifications.append(ref) or (_ for _ in ()).throw(PaystackAPIError("unavailable"))))
    with SessionLocal() as db:
        assert dispatch_or_reconcile_transfer(db, transfer_id) == "uncertain"
    with SessionLocal() as db:
        assert dispatch_or_reconcile_transfer(db, transfer_id) == "uncertain"
    assert len(initiations) == 1
    assert len(verifications) == 1


@pytest.mark.parametrize("status_code", [401, 403, 404])
def test_uncertain_http_status_keeps_reserve_and_verifies_existing_reference(
    fulfillment_db,
    monkeypatch,
    status_code,
):
    SessionLocal, _ = fulfillment_db
    case = make_case(SessionLocal)
    with SessionLocal() as db:
        transfer = prepare_beneficiary_transfer(
            db,
            db.get(SalaryReceipt, case["receipt_id"]),
            db.get(SalaryAllocationExecution, case["execution_id"]),
            db.get(SalaryAllocation, case["allocation_id"]),
            db.get(Beneficiary, case["beneficiary_id"]),
        )
        db.commit()
        transfer_id = transfer.id
        reference = transfer.reference

    initiations = []
    verifications = []

    def rejected_by_provider(**kwargs):
        initiations.append(kwargs)
        raise PaystackTransferUncertain(
            f"Paystack HTTP {status_code} was classified as uncertain."
        )

    monkeypatch.setattr(fulfilment, "initiate_transfer", rejected_by_provider)
    with SessionLocal() as db:
        assert dispatch_or_reconcile_transfer(db, transfer_id) == "uncertain"
        transfer = db.get(BeneficiaryTransfer, transfer_id)
        allocation = db.get(SalaryAllocation, case["allocation_id"])
        reserve = db.scalar(
            select(LedgerTransaction).where(
                LedgerTransaction.idempotency_key
                == f"salary-beneficiary-reserve:{allocation.id}"
            )
        )
        assert transfer.status == "uncertain"
        assert allocation.fulfillment_status == "uncertain"
        assert reserve.status == "posted"

    def verify_existing_reference(ref):
        verifications.append(ref)
        return {
            "reference": ref,
            "amount": 10_000,
            "currency": "NGN",
            "status": "pending",
            "recipient": {"recipient_code": "RCP_test_recipient"},
        }

    monkeypatch.setattr(fulfilment, "verify_transfer", verify_existing_reference)
    with SessionLocal() as db:
        assert dispatch_or_reconcile_transfer(db, transfer_id) == "processing"

    assert len(initiations) == 1
    assert verifications == [reference]


def test_otp_required_transfer_remains_uncertain_and_reserved(fulfillment_db, monkeypatch):
    SessionLocal, _ = fulfillment_db
    case = make_case(SessionLocal)
    with SessionLocal() as db:
        transfer = prepare_beneficiary_transfer(
            db, db.get(SalaryReceipt, case["receipt_id"]),
            db.get(SalaryAllocationExecution, case["execution_id"]),
            db.get(SalaryAllocation, case["allocation_id"]),
            db.get(Beneficiary, case["beneficiary_id"]),
        )
        db.commit()
        transfer_id = transfer.id
    monkeypatch.setattr(fulfilment, "initiate_transfer", lambda **kw: {
        "reference": kw["reference"], "status": "otp", "otp": "never-persist-this",
    })
    with SessionLocal() as db:
        assert dispatch_or_reconcile_transfer(db, transfer_id) == "uncertain"
        transfer = db.get(BeneficiaryTransfer, transfer_id)
        allocation = db.get(SalaryAllocation, case["allocation_id"])
        reserve = db.scalar(select(LedgerTransaction).where(
            LedgerTransaction.idempotency_key == f"salary-beneficiary-reserve:{allocation.id}"
        ))
        assert transfer.status == "uncertain"
        assert allocation.fulfillment_status == "uncertain"
        assert reserve.status == "posted"
        assert "never-persist-this" not in str(transfer.__dict__)


@pytest.mark.parametrize("event_type, provider_status, expected", [
    ("transfer.success", "success", "success"),
    ("transfer.failed", "failed", "failed"),
])
def test_transfer_confirmation_posts_balanced_journal_and_is_idempotent(
    fulfillment_db, monkeypatch, event_type, provider_status, expected
):
    SessionLocal, _ = fulfillment_db
    case = make_case(SessionLocal)
    with SessionLocal() as db:
        transfer = prepare_beneficiary_transfer(
            db, db.get(SalaryReceipt, case["receipt_id"]),
            db.get(SalaryAllocationExecution, case["execution_id"]),
            db.get(SalaryAllocation, case["allocation_id"]),
            db.get(Beneficiary, case["beneficiary_id"]),
        )
        db.commit()
        transfer_id, reference = transfer.id, transfer.reference
    monkeypatch.setattr(fulfilment, "initiate_transfer", lambda **kw: {"reference": kw["reference"], "status": "pending"})
    with SessionLocal() as db:
        assert dispatch_or_reconcile_transfer(db, transfer_id) == "processing"
    provider_data = {
        "reference": reference, "amount": 10_000, "currency": "NGN", "status": provider_status,
        "recipient": {"recipient_code": "RCP_test_recipient"}, "id": "paystack-transfer-id",
    }
    with SessionLocal() as db:
        assert process_transfer_webhook(db, event_type, reference, provider_data) == expected
    with SessionLocal() as db:
        assert process_transfer_webhook(db, event_type, reference, provider_data) == "duplicate"
    with SessionLocal() as db:
        allocation = db.get(SalaryAllocation, case["allocation_id"])
        transfer = db.get(BeneficiaryTransfer, transfer_id)
        assert allocation.fulfillment_status == expected
        assert transfer.status == expected
        journals = db.scalars(select(LedgerTransaction).where(
            LedgerTransaction.idempotency_key.like("salary-beneficiary-%")
        )).all()
        for journal in journals:
            entries = db.scalars(select(LedgerEntry).where(LedgerEntry.transaction_id == journal.id)).all()
            assert sum(row.amount_kobo for row in entries if row.entry_type == "debit") == sum(
                row.amount_kobo for row in entries if row.entry_type == "credit"
            )
        assert sum(row.amount_kobo for row in db.scalars(select(LedgerEntry)).all()
                   if row.entry_type == "debit") == sum(row.amount_kobo for row in db.scalars(select(LedgerEntry)).all()
                                                         if row.entry_type == "credit")
        notifications = db.query(NotificationOutbox).all()
        assert {item.notification_type for item in notifications} == {
            "beneficiary_transfer_processing",
            (
                "beneficiary_transfer_succeeded"
                if expected == "success"
                else "beneficiary_transfer_failed"
            ),
        }
        assert len(notifications) == 2


def test_reversed_transfer_is_not_notified_as_failed(fulfillment_db, monkeypatch):
    SessionLocal, _ = fulfillment_db
    case = make_case(SessionLocal)
    with SessionLocal() as db:
        transfer = prepare_beneficiary_transfer(
            db, db.get(SalaryReceipt, case["receipt_id"]),
            db.get(SalaryAllocationExecution, case["execution_id"]),
            db.get(SalaryAllocation, case["allocation_id"]),
            db.get(Beneficiary, case["beneficiary_id"]),
        )
        db.commit()
        transfer_id, reference = transfer.id, transfer.reference

    monkeypatch.setattr(
        fulfilment,
        "initiate_transfer",
        lambda **kwargs: {"reference": kwargs["reference"], "status": "pending"},
    )
    with SessionLocal() as db:
        assert dispatch_or_reconcile_transfer(db, transfer_id) == "processing"

    monkeypatch.setattr(
        fulfilment,
        "verify_transfer",
        lambda _reference: {
            "reference": reference,
            "amount": 10_000,
            "currency": "NGN",
            "status": "success",
            "recipient": {"recipient_code": "RCP_test_recipient"},
            "id": "verified-transfer-id",
        },
    )
    with SessionLocal() as db:
        assert dispatch_or_reconcile_transfer(db, transfer_id) == "success"

    reversed_data = {
        "reference": reference,
        "amount": 10_000,
        "currency": "NGN",
        "status": "reversed",
        "recipient": {"recipient_code": "RCP_test_recipient"},
        "id": "verified-transfer-id",
    }
    with SessionLocal() as db:
        assert process_transfer_webhook(
            db, "transfer.reversed", reference, reversed_data
        ) == "reversed"

    with SessionLocal() as db:
        assert db.get(BeneficiaryTransfer, transfer_id).status == "reversed"
        assert {
            notification.notification_type
            for notification in db.query(NotificationOutbox).all()
        } == {
            "beneficiary_transfer_processing",
            "beneficiary_transfer_succeeded",
        }


def test_interrupted_processing_recovers_by_verification_only(fulfillment_db, monkeypatch):
    SessionLocal, _ = fulfillment_db
    case = make_case(SessionLocal)
    with SessionLocal() as db:
        transfer = prepare_beneficiary_transfer(
            db, db.get(SalaryReceipt, case["receipt_id"]),
            db.get(SalaryAllocationExecution, case["execution_id"]),
            db.get(SalaryAllocation, case["allocation_id"]),
            db.get(Beneficiary, case["beneficiary_id"]),
        )
        transfer.status = "processing"  # Simulate a crash after durable state, before response persistence.
        db.get(SalaryAllocation, case["allocation_id"]).fulfillment_status = "processing"
        db.commit()
        transfer_id, reference = transfer.id, transfer.reference
    initiations, verifications = [], []
    monkeypatch.setattr(fulfilment, "initiate_transfer", lambda **kw: initiations.append(kw))
    monkeypatch.setattr(fulfilment, "verify_transfer", lambda ref: (verifications.append(ref) or {
        "reference": ref, "amount": 10_000, "currency": "NGN", "status": "success",
        "recipient": {"recipient_code": "RCP_test_recipient"}, "id": "verified-transfer-id",
    }))
    with SessionLocal() as db:
        assert dispatch_or_reconcile_transfer(db, transfer_id) == "success"
        db.commit()
    assert initiations == []
    assert verifications == [reference]
    with SessionLocal() as db:
        assert db.get(BeneficiaryTransfer, transfer_id).status == "success"


def test_transfer_webhook_signature_verification_and_duplicate_delivery(
    fulfillment_db, monkeypatch
):
    SessionLocal, client = fulfillment_db
    delivery_observations = []
    case = make_case(SessionLocal)
    with SessionLocal() as db:
        transfer = prepare_beneficiary_transfer(
            db, db.get(SalaryReceipt, case["receipt_id"]),
            db.get(SalaryAllocationExecution, case["execution_id"]),
            db.get(SalaryAllocation, case["allocation_id"]),
            db.get(Beneficiary, case["beneficiary_id"]),
        )
        db.commit()
        reference = transfer.reference
    secret = "sk_test_sandbox-test-secret"
    monkeypatch.setenv("PAYSTACK_MODE", "test")
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", secret)
    monkeypatch.setattr("app.api.paystack_webhook.verify_transfer", lambda _ref: {
        "reference": reference, "amount": 10_000, "currency": "NGN", "status": "success",
        "recipient": {"recipient_code": "RCP_test_recipient"}, "id": "verified-transfer-id",
    })
    body = json.dumps({"event": "transfer.success", "data": {"reference": reference}}).encode()
    signature = hmac.new(secret.encode(), body, hashlib.sha512).hexdigest()

    def smtp_failure(*_args):
        raise EmailDeliveryUnavailable("private SMTP response")

    monkeypatch.setattr(
        "app.services.notification_outbox_service.email_service.send_email",
        smtp_failure,
    )
    real_delivery = deliver_pending_notifications

    def deliver_after_commit(db):
        with SessionLocal() as verification_db:
            committed_transfer = verification_db.scalar(
                select(BeneficiaryTransfer).where(
                    BeneficiaryTransfer.reference == reference
                )
            )
            assert committed_transfer.status == "success"
            assert verification_db.query(NotificationOutbox).count() == 1
            delivery_observations.append(True)
        return real_delivery(db)

    monkeypatch.setattr(
        "app.api.paystack_webhook.deliver_pending_notifications",
        deliver_after_commit,
    )
    first = client.post("/api/v1/webhooks/paystack", content=body, headers={"x-paystack-signature": signature})
    second = client.post("/api/v1/webhooks/paystack", content=body, headers={"x-paystack-signature": signature})
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"
    assert delivery_observations == [True, True]
    with SessionLocal() as db:
        assert db.get(SalaryAllocation, case["allocation_id"]).fulfillment_status == "success"
        assert db.scalar(select(LedgerTransaction).where(
            LedgerTransaction.idempotency_key == f"salary-beneficiary-settlement:{transfer.id}"
        )).status == "posted"
        notification = db.query(NotificationOutbox).one()
        assert notification.status == "pending"
        assert notification.notification_type == "beneficiary_transfer_succeeded"
