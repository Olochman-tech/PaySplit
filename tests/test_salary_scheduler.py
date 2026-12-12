import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.beneficiary import Beneficiary
from app.models.beneficiary_transfer import BeneficiaryTransfer
from app.models.ledger import LedgerTransaction
from app.models.notification_outbox import NotificationOutbox
from app.models.salary_allocation import SalaryAllocation, SalaryAllocationExecution
from app.models.salary_receipt import SalaryReceipt
from app.models.split_rule import SplitRule
from app.models.user import User
from app.models.wallet import Wallet
from app.providers.paystack import PaystackAPIError, PaystackTransferUncertain
from app.services.email_service import EmailDeliveryUnavailable
from app.services.history_service import list_eligible_salary_receipt_batch
from app.services.salary_scheduler import (
    main as salary_scheduler_main,
    run_scheduled_salary_processing,
)


@pytest.fixture
def scheduler_sessions(monkeypatch):
    monkeypatch.setattr(
        "app.services.notification_outbox_service.email_service.send_email",
        lambda *_args: None,
    )
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    yield SessionLocal
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def _new_user(db) -> User:
    user = User(
        first_name="Scheduled",
        last_name="Owner",
        email=f"scheduled-{uuid.uuid4().hex}@example.com",
        password_hash="test-password-hash",
    )
    db.add(user)
    db.flush()
    return user


def _new_verified_receipt(db, user: User, reference: str) -> SalaryReceipt:
    receipt = SalaryReceipt(
        user_id=user.id,
        provider="paystack",
        provider_reference=reference,
        provider_transaction_id=f"txn-{uuid.uuid4().hex}",
        provider_verified_at=datetime.now(timezone.utc),
        amount_kobo=120000,
        currency="NGN",
        status="pending",
    )
    db.add(receipt)
    db.flush()
    return receipt


def test_scheduler_rejects_session_already_in_transaction(scheduler_sessions):
    with scheduler_sessions() as db:
        db.execute(select(User.id).limit(1))
        assert db.in_transaction()
        with pytest.raises(
            RuntimeError,
            match="fresh, exclusively owned SQLAlchemy session",
        ):
            run_scheduled_salary_processing(db)


def test_scheduler_cli_uses_a_fresh_session(scheduler_sessions, monkeypatch):
    monkeypatch.setattr("app.core.database.SessionLocal", scheduler_sessions)
    assert salary_scheduler_main() == 0


def test_scheduler_processes_verified_receipts_once_and_skips_unverified_rules(scheduler_sessions):
    with scheduler_sessions() as db:
        user = _new_user(db)
        invalid_user = _new_user(db)
        valid_receipt = _new_verified_receipt(db, user, "PAY-SCHEDULE-VALID")
        invalid_receipt = _new_verified_receipt(
            db, invalid_user, "PAY-SCHEDULE-INVALID-RULE"
        )
        unverified_receipt = SalaryReceipt(
            user_id=user.id,
            provider="paystack",
            provider_reference="PAY-SCHEDULE-UNVERIFIED",
            amount_kobo=120000,
            currency="NGN",
            status="pending",
        )
        wallet = Wallet(user_id=user.id, name="Scheduled wallet", category="Savings")
        db.add_all([unverified_receipt, wallet])
        db.flush()
        db.add_all([
            SplitRule(
                user_id=user.id,
                destination_type="wallet",
                destination_id=wallet.id,
                allocation_type="fixed",
                value=50000,
                priority=1,
                status="active",
            ),
            SplitRule(
                user_id=invalid_user.id,
                destination_type="wallets",
                destination_id=uuid.uuid4(),
                allocation_type="fixed",
                value=1000,
                priority=2,
                status="active",
            ),
        ])
        db.commit()
        eligible_ids = {
            receipt.id
            for receipt in list_eligible_salary_receipt_batch(db, limit=10)
        }
        first_batch = list_eligible_salary_receipt_batch(db, limit=1)
        second_batch = list_eligible_salary_receipt_batch(
            db,
            after_id=first_batch[0].id,
            limit=1,
        )
        valid_receipt_id = valid_receipt.id
        invalid_receipt_id = invalid_receipt.id
        unverified_receipt_id = unverified_receipt.id
        wallet_id = wallet.id
        user_id = user.id
        assert eligible_ids == {valid_receipt_id, invalid_receipt_id}
        assert len(first_batch) == 1
        assert len(second_batch) == 1

    with scheduler_sessions() as db:
        result = run_scheduled_salary_processing(db, receipt_batch_size=1)

    assert result["processed_receipts"] == 1
    assert result["failed_receipts"] == 1
    assert result["already_processed"] == 0

    with scheduler_sessions() as db:
        assert db.get(SalaryReceipt, valid_receipt_id).status == "received"
        assert db.get(SalaryReceipt, invalid_receipt_id).status == "pending"
        assert db.get(SalaryReceipt, unverified_receipt_id).status == "pending"
        execution = db.scalar(
            select(SalaryAllocationExecution).where(
                SalaryAllocationExecution.salary_receipt_id == valid_receipt_id
            )
        )
        assert execution is not None
        assert execution.total_allocated_kobo == 50000
        assert execution.remaining_kobo == 70000
        assert db.scalar(
            select(SalaryAllocationExecution.id).where(
                SalaryAllocationExecution.salary_receipt_id == invalid_receipt_id
            )
        ) is None
        assert db.scalar(
            select(SalaryAllocationExecution.id).where(
                SalaryAllocationExecution.salary_receipt_id == unverified_receipt_id
            )
        ) is None
        assert db.query(LedgerTransaction).filter_by(
            idempotency_key=f"salary-receipt:{valid_receipt_id}"
        ).count() == 1
        assert db.query(LedgerTransaction).filter_by(
            idempotency_key=f"salary-receipt:{invalid_receipt_id}"
        ).count() == 0
        assert db.query(Wallet).filter_by(id=wallet_id, user_id=user_id).one()
        notifications = db.query(NotificationOutbox).all()
        assert {item.notification_type for item in notifications} == {
            "salary_received",
            "salary_allocation_completed",
            "wallet_allocation_completed",
        }
        assert all(item.status == "sent" for item in notifications)

    with scheduler_sessions() as db:
        repeated = run_scheduled_salary_processing(db, receipt_batch_size=1)
    assert repeated["processed_receipts"] == 0
    assert repeated["failed_receipts"] == 1


def test_scheduler_recovers_existing_uncertain_transfer_without_resubmitting(
    scheduler_sessions,
    monkeypatch,
):
    with scheduler_sessions() as db:
        user = _new_user(db)
        receipt = SalaryReceipt(
            user_id=user.id,
            provider="paystack",
            provider_reference="PAY-SCHEDULE-TRANSFER",
            amount_kobo=10000,
            currency="NGN",
            status="received",
            received_at=datetime.now(timezone.utc),
        )
        beneficiary = Beneficiary(
            user_id=user.id,
            name="Scheduled recipient",
            category="Housing",
            bank_name="Test Bank",
            bank_code="001",
            account_name="Recipient",
            account_number_last4="1234",
            recipient_code=f"RCP_{uuid.uuid4().hex}",
        )
        db.add_all([receipt, beneficiary])
        db.flush()
        rule = SplitRule(
            user_id=user.id,
            destination_type="beneficiary",
            destination_id=beneficiary.id,
            allocation_type="fixed",
            value=10000,
            priority=1,
            status="active",
        )
        db.add(rule)
        db.flush()
        execution = SalaryAllocationExecution(
            salary_receipt_id=receipt.id,
            user_id=user.id,
            salary_kobo=10000,
            total_allocated_kobo=10000,
            remaining_kobo=0,
            status="ready",
        )
        db.add(execution)
        db.flush()
        allocation = SalaryAllocation(
            execution_id=execution.id,
            split_rule_id=rule.id,
            destination_type="beneficiary",
            destination_id=beneficiary.id,
            allocation_type="fixed",
            priority=1,
            requested_kobo=10000,
            available_kobo=10000,
            allocated_kobo=10000,
            status="allocated",
            fulfillment_status="processing",
        )
        db.add(allocation)
        db.flush()
        transfer = BeneficiaryTransfer(
            allocation_id=allocation.id,
            salary_receipt_id=receipt.id,
            user_id=user.id,
            beneficiary_id=beneficiary.id,
            reference=f"ps-{allocation.id.hex}",
            amount_kobo=10000,
            currency="NGN",
            status="uncertain",
        )
        db.add(transfer)
        db.commit()
        receipt_id = receipt.id
        reference = transfer.reference

    initiations = []
    verifications = []

    def unexpected_initiation(**kwargs):
        initiations.append(kwargs)
        raise AssertionError("An uncertain transfer must not be initiated again.")

    def unavailable_verification(transfer_reference):
        verifications.append(transfer_reference)
        raise PaystackAPIError("provider unavailable")

    monkeypatch.setattr(
        "app.services.allocation_fulfillment.initiate_transfer",
        unexpected_initiation,
    )
    monkeypatch.setattr(
        "app.services.allocation_fulfillment.verify_transfer",
        unavailable_verification,
    )

    with scheduler_sessions() as db:
        result = run_scheduled_salary_processing(db)

    assert result["processed_receipts"] == 0
    assert result["transfer_receipts_checked"] == 1
    assert result["uncertain_transfers"] == 1
    assert initiations == []
    assert verifications == [reference]
    with scheduler_sessions() as db:
        assert db.get(SalaryReceipt, receipt_id).status == "received"
        assert db.query(BeneficiaryTransfer).one().status == "uncertain"


def test_notification_delivery_failure_does_not_count_as_salary_failure(
    scheduler_sessions,
    monkeypatch,
):
    with scheduler_sessions() as db:
        user = _new_user(db)
        receipt = _new_verified_receipt(
            db, user, "PAY-SCHEDULE-NOTIFICATION-FAILURE"
        )
        wallet = Wallet(
            user_id=user.id,
            name="Notification test wallet",
            category="Savings",
        )
        db.add(wallet)
        db.flush()
        db.add(SplitRule(
            user_id=user.id,
            destination_type="wallet",
            destination_id=wallet.id,
            allocation_type="fixed",
            value=5000,
            priority=1,
            status="active",
        ))
        db.commit()
        receipt_id = receipt.id

    def smtp_failure(*_args):
        raise EmailDeliveryUnavailable("private SMTP response")

    monkeypatch.setattr(
        "app.services.notification_outbox_service.email_service.send_email",
        smtp_failure,
    )
    with scheduler_sessions() as db:
        result = run_scheduled_salary_processing(db)

    assert result["failed_receipts"] == 0
    assert result["processed_receipts"] == 1
    assert result["notifications_retrying"] == 3
    assert result["notification_dispatch_errors"] == 0
    with scheduler_sessions() as db:
        assert db.get(SalaryReceipt, receipt_id).status == "received"
        assert db.query(LedgerTransaction).filter_by(
            idempotency_key=f"salary-receipt:{receipt_id}",
            status="posted",
        ).count() == 1
        notifications = db.query(NotificationOutbox).all()
        assert len(notifications) == 3
        assert all(item.status == "pending" for item in notifications)
        assert all(
            item.last_error_category == "email_delivery_unavailable"
            for item in notifications
        )
