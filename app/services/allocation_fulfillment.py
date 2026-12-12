"""Idempotent wallet fulfilment and Paystack beneficiary-transfer lifecycle."""
import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.beneficiary import Beneficiary
from app.models.beneficiary_transfer import BeneficiaryTransfer
from app.models.ledger import LedgerEntry, LedgerTransaction
from app.models.salary_allocation import SalaryAllocation, SalaryAllocationExecution
from app.models.salary_receipt import SalaryReceipt
from app.models.split_rule import SplitRule
from app.models.user import User
from app.models.wallet import Wallet
from app.models.webhook_event import WebhookEvent
from app.providers.paystack import (
    PaystackAPIError,
    PaystackTransferRejected,
    PaystackTransferUncertain,
    initiate_transfer,
    verify_transfer,
)
from app.services.ledger_service import (
    add_ledger_entry,
    create_ledger_transaction,
    get_or_create_beneficiary_account,
    get_or_create_user_account,
    get_or_create_wallet_account,
    post_ledger_transaction,
    reverse_ledger_transaction,
)
from app.services.notification_outbox_service import enqueue_notification


TRANSFER_FINAL_STATUSES = {"success", "failed", "reversed"}
TRANSFER_IN_PROGRESS_STATUSES = {"pending", "queued", "processing"}
TRANSFER_FAILED_STATUSES = {"failed", "rejected", "abandoned", "blocked"}


class InvalidAllocationDestination(Exception):
    """Persisted allocation destination no longer matches its owner/receipt."""


def _post_pair(
    db: Session,
    user_id: uuid.UUID,
    key: str,
    transaction_type: str,
    debit_account,
    credit_account,
    amount_kobo: int,
) -> LedgerTransaction:
    existing = db.scalar(
        select(LedgerTransaction).where(LedgerTransaction.idempotency_key == key)
    )
    if existing is not None:
        if (
            existing.user_id != user_id
            or existing.transaction_type != transaction_type
            or existing.status != "posted"
        ):
            raise ValueError("Existing idempotent journal has conflicting identity or status.")
        entries = db.scalars(
            select(LedgerEntry)
            .where(LedgerEntry.transaction_id == existing.id)
            .order_by(LedgerEntry.entry_type, LedgerEntry.account_id)
        ).all()
        expected = sorted(
            [
                ("debit", debit_account.id, amount_kobo, debit_account.currency),
                ("credit", credit_account.id, amount_kobo, credit_account.currency),
            ],
            key=lambda item: (item[0], str(item[1])),
        )
        actual = [
            (entry.entry_type, entry.account_id, entry.amount_kobo, entry.currency)
            for entry in entries
        ]
        if len(entries) != 2 or actual != expected:
            raise ValueError("Existing idempotent journal does not match the requested posting.")
        return existing

    transaction = create_ledger_transaction(
        db,
        user_id,
        transaction_type,
        idempotency_key=key,
    )
    if transaction.status == "draft":
        add_ledger_entry(db, transaction.id, debit_account.id, "debit", amount_kobo)
        add_ledger_entry(db, transaction.id, credit_account.id, "credit", amount_kobo)
        post_ledger_transaction(db, transaction.id)
    else:
        raise ValueError("Unexpected idempotent journal state.")
    return transaction


def _validate_allocation_relationships(
    db: Session,
    receipt: SalaryReceipt,
    execution: SalaryAllocationExecution,
    allocation: SalaryAllocation,
    destination,
    destination_type: str,
) -> None:
    if (
        execution.salary_receipt_id != receipt.id
        or execution.user_id != receipt.user_id
        or execution.salary_kobo != receipt.amount_kobo
        or allocation.execution_id != execution.id
        or allocation.destination_type != destination_type
        or allocation.destination_id != destination.id
        or allocation.status != "allocated"
        or destination.user_id != receipt.user_id
    ):
        raise InvalidAllocationDestination("Allocation ownership or execution relationship is invalid.")

    rule = db.scalar(
        select(SplitRule)
        .where(SplitRule.id == allocation.split_rule_id)
        .with_for_update()
    )
    if (
        rule is None
        or rule.user_id != receipt.user_id
        or rule.destination_type != destination_type
        or rule.destination_id != destination.id
    ):
        raise InvalidAllocationDestination("Split rule ownership or destination relationship is invalid.")


def fulfil_wallet_allocation(
    db: Session,
    receipt: SalaryReceipt,
    execution: SalaryAllocationExecution,
    allocation: SalaryAllocation,
    wallet: Wallet,
) -> bool:
    """Move the allocation from unallocated salary into the owned wallet."""
    _validate_allocation_relationships(
        db, receipt, execution, allocation, wallet, "wallet"
    )
    if allocation.fulfillment_status == "success":
        return False
    if allocation.fulfillment_status != "pending":
        raise ValueError("Wallet allocation is not in a fulfilable state.")

    _assert_execution_allocation_total(db, execution)

    unallocated = get_or_create_user_account(db, receipt.user_id, "unallocated_liability")
    wallet_account = get_or_create_wallet_account(db, receipt.user_id, wallet.id)
    _post_pair(
        db,
        receipt.user_id,
        f"salary-wallet-allocation:{allocation.id}",
        "salary_wallet_allocation",
        unallocated,
        wallet_account,
        allocation.allocated_kobo,
    )
    allocation.fulfillment_status = "success"
    db.flush()
    user = db.get(User, receipt.user_id)
    if user is None:
        raise ValueError("Wallet allocation owner was not found.")
    amount_whole, amount_fraction = divmod(allocation.allocated_kobo, 100)
    amount = f"NGN {amount_whole:,}.{amount_fraction:02d}"
    enqueue_notification(
        db,
        user_id=user.id,
        recipient_email=user.email,
        notification_type="wallet_allocation_completed",
        idempotency_key=f"wallet-allocation-completed:{allocation.id}",
        subject="Wallet allocation complete",
        message=f"{amount} has been credited to your {wallet.name} wallet.",
    )
    return True


def prepare_beneficiary_transfer(
    db: Session,
    receipt: SalaryReceipt,
    execution: SalaryAllocationExecution,
    allocation: SalaryAllocation,
    beneficiary: Beneficiary,
) -> BeneficiaryTransfer:
    """Reserve salary and create the durable transfer before any provider call."""
    _validate_allocation_relationships(
        db, receipt, execution, allocation, beneficiary, "beneficiary"
    )
    if allocation.allocated_kobo <= 0:
        raise InvalidAllocationDestination("Beneficiary allocation amount must be positive.")

    existing = db.scalar(
        select(BeneficiaryTransfer)
        .where(BeneficiaryTransfer.allocation_id == allocation.id)
        .with_for_update()
    )
    if existing is not None:
        return existing
    if allocation.fulfillment_status != "pending":
        raise ValueError("Beneficiary allocation has no recoverable transfer record.")

    _assert_execution_allocation_total(db, execution)

    unallocated = get_or_create_user_account(db, receipt.user_id, "unallocated_liability")
    payable = get_or_create_beneficiary_account(db, receipt.user_id, beneficiary.id)
    _post_pair(
        db,
        receipt.user_id,
        f"salary-beneficiary-reserve:{allocation.id}",
        "salary_beneficiary_reserved",
        unallocated,
        payable,
        allocation.allocated_kobo,
    )

    transfer = BeneficiaryTransfer(
        allocation_id=allocation.id,
        salary_receipt_id=receipt.id,
        user_id=receipt.user_id,
        beneficiary_id=beneficiary.id,
        reference=f"ps-{allocation.id.hex}",
        amount_kobo=allocation.allocated_kobo,
        currency=receipt.currency,
        status="pending",
    )
    db.add(transfer)
    allocation.fulfillment_status = "pending"
    db.flush()
    return transfer


def _assert_execution_allocation_total(
    db: Session, execution: SalaryAllocationExecution
) -> None:
    locked_execution = db.scalar(
        select(SalaryAllocationExecution)
        .where(SalaryAllocationExecution.id == execution.id)
        .with_for_update()
    )
    if locked_execution is None:
        raise ValueError("Salary allocation execution is missing.")
    allocated = int(db.scalar(
        select(func.coalesce(func.sum(SalaryAllocation.allocated_kobo), 0))
        .where(
            SalaryAllocation.execution_id == execution.id,
            SalaryAllocation.status == "allocated",
        )
    ) or 0)
    if allocated > locked_execution.salary_kobo:
        raise ValueError("Salary allocation instructions exceed the confirmed salary amount.")


def _lock_transfer_context(db: Session, transfer_id: uuid.UUID):
    transfer = db.scalar(
        select(BeneficiaryTransfer)
        .where(BeneficiaryTransfer.id == transfer_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if transfer is None:
        return None
    allocation = db.scalar(
        select(SalaryAllocation)
        .where(SalaryAllocation.id == transfer.allocation_id)
        .with_for_update()
    )
    execution = db.scalar(
        select(SalaryAllocationExecution)
        .where(SalaryAllocationExecution.id == allocation.execution_id)
        .with_for_update()
    ) if allocation else None
    receipt = db.scalar(
        select(SalaryReceipt)
        .where(SalaryReceipt.id == transfer.salary_receipt_id)
        .with_for_update()
    )
    beneficiary = db.scalar(
        select(Beneficiary)
        .where(Beneficiary.id == transfer.beneficiary_id)
        .with_for_update()
    )
    if (
        allocation is None or execution is None or receipt is None or beneficiary is None
        or allocation.destination_type != "beneficiary"
        or allocation.destination_id != beneficiary.id
        or allocation.status != "allocated"
        or allocation.allocated_kobo != transfer.amount_kobo
        or execution.salary_receipt_id != receipt.id
        or execution.salary_kobo != receipt.amount_kobo
        or execution.user_id != transfer.user_id
        or receipt.user_id != transfer.user_id
        or beneficiary.user_id != transfer.user_id
        or transfer.currency != receipt.currency
        or transfer.reference != f"ps-{allocation.id.hex}"
    ):
        raise InvalidAllocationDestination("Transfer ownership or amount integrity check failed.")
    return transfer, allocation, execution, receipt, beneficiary


def _mark_transfer_status(
    db: Session,
    transfer: BeneficiaryTransfer,
    allocation: SalaryAllocation,
    execution: SalaryAllocationExecution,
    receipt: SalaryReceipt,
    beneficiary: Beneficiary,
    provider_status: str,
    provider_data: dict,
) -> str:
    """Apply a transfer status and its corresponding journal."""
    previous_status = transfer.status
    mapped = (
        "failed" if provider_status in TRANSFER_FAILED_STATUSES
        else provider_status if provider_status in TRANSFER_FINAL_STATUSES
        else "processing" if provider_status in TRANSFER_IN_PROGRESS_STATUSES
        else "uncertain"
    )
    if transfer.status in TRANSFER_FINAL_STATUSES:
        if mapped in {"uncertain", "processing"} or transfer.status == mapped:
            return transfer.status
        if mapped != "reversed" or transfer.status != "success":
            raise ValueError("Conflicting terminal Paystack transfer status.")
    if mapped == "uncertain":
        transfer.status = "uncertain"
        allocation.fulfillment_status = "uncertain"
        if provider_data.get("transfer_code"):
            transfer.provider_transfer_code = str(provider_data["transfer_code"])
        if provider_data.get("id") is not None:
            transfer.provider_transfer_id = str(provider_data["id"])
        db.flush()
        _enqueue_transfer_status_notification(
            db, transfer, previous_status, "uncertain"
        )
        return mapped

    if mapped == "processing":
        transfer.status = "processing"
        allocation.fulfillment_status = "processing"
        if provider_data.get("transfer_code"):
            transfer.provider_transfer_code = str(provider_data["transfer_code"])
        if provider_data.get("id") is not None:
            transfer.provider_transfer_id = str(provider_data["id"])
        db.flush()
        _enqueue_transfer_status_notification(
            db, transfer, previous_status, "processing"
        )
        return mapped

    reserve_key = f"salary-beneficiary-reserve:{allocation.id}"
    reserve = db.scalar(
        select(LedgerTransaction).where(LedgerTransaction.idempotency_key == reserve_key)
    )
    if reserve is None or reserve.status not in {"posted", "reversed"}:
        raise ValueError("Beneficiary salary reservation is missing or incomplete.")

    settlement_key = f"salary-beneficiary-settlement:{transfer.id}"
    settlement = db.scalar(
        select(LedgerTransaction).where(LedgerTransaction.idempotency_key == settlement_key)
    )
    if mapped == "success":
        already_fulfilled = int(db.scalar(
            select(func.coalesce(func.sum(SalaryAllocation.allocated_kobo), 0))
            .where(
                SalaryAllocation.execution_id == execution.id,
                SalaryAllocation.fulfillment_status == "success",
                SalaryAllocation.id != allocation.id,
            )
        ) or 0)
        if already_fulfilled + allocation.allocated_kobo > execution.salary_kobo:
            raise ValueError("Confirmed fulfilment would exceed the salary receipt amount.")
        if settlement is None:
            payable = get_or_create_beneficiary_account(db, receipt.user_id, beneficiary.id)
            collection = get_or_create_user_account(db, receipt.user_id, "collection_asset")
            _post_pair(
                db, receipt.user_id, settlement_key, "beneficiary_transfer_settlement",
                payable, collection, transfer.amount_kobo,
            )
        elif settlement.status != "posted":
            raise ValueError("Existing transfer settlement is not posted.")
        transfer.status = "success"
        allocation.fulfillment_status = "success"
        transfer.completed_at = datetime.now(timezone.utc)
    elif mapped == "failed":
        if settlement is not None and settlement.status == "posted":
            raise ValueError("A settled beneficiary transfer cannot be marked failed.")
        _reverse_once(db, reserve, "Release salary after confirmed failed transfer.")
        transfer.status = "failed"
        allocation.fulfillment_status = "failed"
        transfer.completed_at = datetime.now(timezone.utc)
    else:  # provider_status == reversed
        if settlement is not None and settlement.status == "posted":
            _reverse_once(db, settlement, "Reverse confirmed Paystack transfer reversal.")
        _reverse_once(db, reserve, "Release salary after reversed Paystack transfer.")
        transfer.status = "reversed"
        allocation.fulfillment_status = "reversed"
        transfer.completed_at = datetime.now(timezone.utc)

    if provider_data.get("transfer_code"):
        transfer.provider_transfer_code = str(provider_data["transfer_code"])
    if provider_data.get("id") is not None:
        transfer.provider_transfer_id = str(provider_data["id"])
    db.flush()
    _enqueue_transfer_status_notification(
        db, transfer, previous_status, mapped
    )
    return mapped


def _enqueue_transfer_status_notification(
    db: Session,
    transfer: BeneficiaryTransfer,
    previous_status: str,
    new_status: str,
) -> None:
    if previous_status == new_status:
        return

    notification_types = {
        "success": (
            "beneficiary_transfer_succeeded",
            "Beneficiary transfer successful",
            "Your beneficiary transfer was confirmed successful.",
        ),
        "failed": (
            "beneficiary_transfer_failed",
            "Beneficiary transfer failed",
            "Your beneficiary transfer failure was confirmed and the reserved funds were released.",
        ),
        "processing": (
            "beneficiary_transfer_processing",
            "Beneficiary transfer processing",
            "Your beneficiary transfer is being processed. It has not yet been confirmed successful.",
        ),
        "uncertain": (
            "beneficiary_transfer_uncertain",
            "Beneficiary transfer status under review",
            "We could not confirm your beneficiary transfer status. The transfer is being reconciled; it is not confirmed successful or failed.",
        ),
    }
    notification = notification_types.get(new_status)
    if notification is None:
        return

    user = db.get(User, transfer.user_id)
    if user is None:
        raise ValueError("Beneficiary transfer owner was not found.")
    amount_whole, amount_fraction = divmod(transfer.amount_kobo, 100)
    amount = f"NGN {amount_whole:,}.{amount_fraction:02d}"
    notification_type, subject, message = notification
    enqueue_notification(
        db,
        user_id=user.id,
        recipient_email=user.email,
        notification_type=notification_type,
        idempotency_key=(
            f"beneficiary-transfer:{transfer.id}:"
            f"{previous_status}:{new_status}"
        ),
        subject=subject,
        message=f"{message} Amount: {amount}.",
    )


def _reverse_once(db: Session, transaction: LedgerTransaction, description: str) -> None:
    existing = db.scalar(
        select(LedgerTransaction).where(LedgerTransaction.reversal_of_id == transaction.id)
    )
    if existing is None:
        reverse_ledger_transaction(db, transaction.id, description)


def _verified_transfer_matches(transfer: BeneficiaryTransfer, beneficiary: Beneficiary, data: dict) -> bool:
    provider_recipient = data.get("recipient")
    recipient_code = provider_recipient.get("recipient_code") if isinstance(provider_recipient, dict) else None
    return (
        str(data.get("reference")) == transfer.reference
        and data.get("amount") == transfer.amount_kobo
        and data.get("currency") == transfer.currency
        and recipient_code == beneficiary.recipient_code
    )


def _process_verified_transfer_status(
    db: Session,
    transfer_id: uuid.UUID,
    expected_event: str | None,
    data: dict,
) -> str:
    context = _lock_transfer_context(db, transfer_id)
    if context is None:
        raise ValueError("Beneficiary transfer not found.")
    transfer, allocation, execution, receipt, beneficiary = context
    if not _verified_transfer_matches(transfer, beneficiary, data):
        raise ValueError("Verified Paystack transfer does not match the durable transfer record.")
    provider_status = str(data.get("status", "")).lower()
    if expected_event:
        expected_status = {
            "transfer.success": "success",
            "transfer.failed": "failed",
            "transfer.reversed": "reversed",
        }[expected_event]
        if provider_status != expected_status:
            raise ValueError("Paystack webhook and verified transfer statuses do not match.")
    return _mark_transfer_status(
        db, transfer, allocation, execution, receipt, beneficiary, provider_status, data
    )


def dispatch_or_reconcile_transfer(db: Session, transfer_id: uuid.UUID) -> str:
    """Initiate pending work once; verify processing/uncertain work without resending."""
    context = _lock_transfer_context(db, transfer_id)
    if context is None:
        raise ValueError("Beneficiary transfer not found.")
    transfer, allocation, _execution, receipt, beneficiary = context
    if transfer.status in TRANSFER_FINAL_STATUSES:
        return transfer.status

    if transfer.status == "pending":
        if receipt.status != "received":
            raise ValueError("Salary receipt must be committed before transfer initiation.")
        # Commit the processing state before crossing the network boundary. If the
        # process dies after this point, recovery verifies the same reference and
        # never blindly creates another transfer.
        transfer.initiated_at = datetime.now(timezone.utc)
        recipient_code = beneficiary.recipient_code
        reference = transfer.reference
        amount_kobo = transfer.amount_kobo
        transfer_id_for_call = transfer.id
        _mark_transfer_status(
            db,
            transfer,
            allocation,
            _execution,
            receipt,
            beneficiary,
            "processing",
            {},
        )
        db.commit()
        try:
            result = initiate_transfer(
                amount_kobo=amount_kobo,
                recipient_code=recipient_code,
                reference=reference,
                reason=f"PaySplit salary allocation {allocation.id}",
            )
        except (PaystackTransferRejected, PaystackTransferUncertain, PaystackAPIError):
            context = _lock_transfer_context(db, transfer_id_for_call)
            if context:
                _mark_transfer_status(db, *context[:5], "uncertain", {})
            db.commit()
            return "uncertain"
        except Exception:
            context = _lock_transfer_context(db, transfer_id_for_call)
            if context:
                _mark_transfer_status(db, *context[:5], "uncertain", {})
            db.commit()
            return "uncertain"

        context = _lock_transfer_context(db, transfer_id_for_call)
        if context:
            # A successful initiation response only means accepted/queued. OTP
            # and unrecognized statuses remain uncertain until verified.
            provider_status = str(result.get("status", "")).lower()
            mapped_status = (
                "processing"
                if provider_status in TRANSFER_IN_PROGRESS_STATUSES | {"success"}
                else "uncertain"
            )
            _mark_transfer_status(db, *context[:5], mapped_status, result)
        db.commit()
        return mapped_status

    # A repeated webhook/admin recovery verifies the deterministic reference;
    # processing and uncertain outcomes are never resubmitted.
    reference = transfer.reference
    try:
        result = verify_transfer(reference)
        context = _lock_transfer_context(db, transfer.id)
        if context is None:
            raise ValueError("Beneficiary transfer not found.")
        if not _verified_transfer_matches(context[0], context[4], result):
            raise ValueError("Verified Paystack transfer does not match its record.")
        outcome = _mark_transfer_status(
            db, *context[:5], str(result.get("status", "")).lower(), result
        )
        db.commit()
        return outcome
    except PaystackAPIError:
        context = _lock_transfer_context(db, transfer.id)
        if context:
            _mark_transfer_status(db, *context[:5], "uncertain", {})
        db.commit()
        return "uncertain"


def dispatch_receipt_transfers(db: Session, receipt_id: uuid.UUID) -> list[str]:
    transfer_ids = list(db.scalars(
        select(BeneficiaryTransfer.id)
        .where(BeneficiaryTransfer.salary_receipt_id == receipt_id)
        .order_by(BeneficiaryTransfer.id)
    ).all())
    outcomes = []
    for transfer_id in transfer_ids:
        try:
            outcomes.append(dispatch_or_reconcile_transfer(db, transfer_id))
        except Exception:
            db.rollback()
            # Durable transfer state remains available for a later verified retry.
            outcomes.append("uncertain")
    return outcomes


def process_transfer_webhook(
    db: Session,
    event_type: str,
    reference: str,
    verified_data: dict,
) -> str:
    event_id = f"{event_type}:{reference}"
    transfer = db.scalar(
        select(BeneficiaryTransfer)
        .where(BeneficiaryTransfer.reference == reference)
        .with_for_update()
    )
    if transfer is None:
        return "ignored"
    existing_event = db.scalar(
        select(WebhookEvent).where(
            WebhookEvent.provider == "paystack",
            WebhookEvent.event_id == event_id,
        )
    )
    if existing_event is not None and existing_event.status == "processed":
        return "duplicate"

    outcome = _process_verified_transfer_status(db, transfer.id, event_type, verified_data)
    if existing_event is None:
        existing_event = WebhookEvent(
            provider="paystack", event_id=event_id, event_type=event_type,
            status="processed", processed_at=datetime.now(timezone.utc),
        )
        db.add(existing_event)
    else:
        existing_event.status = "processed"
        existing_event.processed_at = datetime.now(timezone.utc)
    db.commit()
    return outcome
