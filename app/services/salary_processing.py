import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.salary_allocation import SalaryAllocation, SalaryAllocationExecution
from app.models.salary_receipt import SalaryReceipt
from app.models.split_rule import SplitRule
from app.models.beneficiary import Beneficiary
from app.models.user import User
from app.models.wallet import Wallet
from app.services.allocation_fulfillment import (
    fulfil_wallet_allocation,
    prepare_beneficiary_transfer,
)
from app.services.allocation_engine import evaluate_allocations
from app.services.ledger_service import (
    add_ledger_entry,
    create_ledger_transaction,
    get_or_create_user_account,
    post_ledger_transaction,
)
from app.services.notification_outbox_service import enqueue_notification


class InvalidSalaryAllocationRule(Exception):
    """An active rule points to an invalid, stale, or foreign destination."""


class InvalidVerifiedSalaryPayment(Exception):
    """Provider verification does not match the stored salary receipt."""


def record_verified_paystack_payment(
    db: Session,
    receipt_id: uuid.UUID,
    verified: dict,
) -> bool:
    """Persist proof of a successful provider verification for controlled recovery."""
    receipt = db.scalar(
        select(SalaryReceipt)
        .where(SalaryReceipt.id == receipt_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if receipt is None or receipt.provider != "paystack":
        raise InvalidVerifiedSalaryPayment("Paystack salary receipt was not found.")
    if receipt.status == "received":
        return False
    if receipt.status not in {"pending", "initialization_failed"}:
        raise InvalidVerifiedSalaryPayment("Salary receipt is not eligible for verification.")
    if (
        verified.get("status") != "success"
        or verified.get("reference") != receipt.provider_reference
        or verified.get("amount") != receipt.amount_kobo
        or verified.get("currency") != receipt.currency
        or verified.get("id") is None
    ):
        raise InvalidVerifiedSalaryPayment("Verified payment does not match salary receipt.")

    transaction_id = str(verified["id"])
    if receipt.provider_transaction_id not in (None, transaction_id):
        raise InvalidVerifiedSalaryPayment("Receipt is already linked to another provider transaction.")

    receipt.provider_transaction_id = transaction_id
    if receipt.provider_verified_at is None:
        receipt.provider_verified_at = datetime.now(timezone.utc)
    db.commit()
    return True


def process_confirmed_salary(
    db: Session,
    receipt_id: uuid.UUID,
    verified: dict,
    *,
    expected_user_id: uuid.UUID | None = None,
) -> bool:
    """Persist receipt confirmation, its journal, and allocation instructions atomically.

    Returns False when another delivery already completed or allocated this receipt.
    The caller owns the SQLAlchemy transaction and must commit or roll it back.
    """
    receipt_statement = select(SalaryReceipt).where(SalaryReceipt.id == receipt_id)
    if expected_user_id is not None:
        receipt_statement = receipt_statement.where(SalaryReceipt.user_id == expected_user_id)
    receipt = db.scalar(
        receipt_statement
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if receipt is None:
        raise ValueError("Salary receipt not found.")
    if receipt.status == "received":
        return False
    if receipt.status not in {"pending", "initialization_failed"}:
        raise ValueError("Salary receipt is not eligible for processing.")
    if (
        receipt.provider != "paystack"
        or receipt.provider_verified_at is None
        or receipt.provider_transaction_id is None
        or str(verified.get("id")) != receipt.provider_transaction_id
    ):
        raise InvalidVerifiedSalaryPayment(
            "Receipt does not contain matching evidence of a verified Paystack payment."
        )
    receipt_user = db.get(User, receipt.user_id)
    if receipt_user is None:
        raise InvalidSalaryAllocationRule("Salary receipt user does not exist.")

    rules = db.scalars(
        select(SplitRule)
        .where(
            SplitRule.user_id == receipt.user_id,
            SplitRule.status == "active",
        )
        .order_by(SplitRule.id)
        .with_for_update()
    ).all()

    # Lock destination rows in a fixed table and primary-key order after locking
    # the rules. This prevents an owner/destination edit or deletion from
    # invalidating the validation before the transaction commits.
    wallet_ids = sorted(
        {rule.destination_id for rule in rules if rule.destination_type == "wallet"},
        key=str,
    )
    beneficiary_ids = sorted(
        {rule.destination_id for rule in rules if rule.destination_type == "beneficiary"},
        key=str,
    )
    locked_wallets = db.scalars(
        select(Wallet).where(Wallet.id.in_(wallet_ids)).order_by(Wallet.id).with_for_update()
    ).all() if wallet_ids else []
    locked_beneficiaries = db.scalars(
        select(Beneficiary)
        .where(Beneficiary.id.in_(beneficiary_ids))
        .order_by(Beneficiary.id)
        .with_for_update()
    ).all() if beneficiary_ids else []
    destinations_by_key = {
        ("wallet", destination.id): destination for destination in locked_wallets
    }
    destinations_by_key.update({
        ("beneficiary", destination.id): destination
        for destination in locked_beneficiaries
    })

    destinations = {}
    destination_models = {"wallet": Wallet, "beneficiary": Beneficiary}
    for rule in rules:
        if rule.user_id != receipt.user_id:
            raise InvalidSalaryAllocationRule("Split rule ownership does not match salary receipt.")
        destination_model = destination_models.get(rule.destination_type)
        if destination_model is None:
            raise InvalidSalaryAllocationRule("Split rule has an unsupported destination type.")
        destination = destinations_by_key.get((rule.destination_type, rule.destination_id))
        if destination is None or destination.user_id != receipt.user_id:
            raise InvalidSalaryAllocationRule(
                "Split rule destination is missing or is not owned by the salary receipt user."
            )
        destinations[str(rule.id)] = (rule.destination_type, destination)

    result = evaluate_allocations(receipt.amount_kobo, rules)

    for item in result["allocations"]:
        expected_destination = destinations.get(item["rule_id"])
        if expected_destination is None:
            raise InvalidSalaryAllocationRule("Allocation result references an unknown split rule.")
        if (
            item["destination_type"] != expected_destination[0]
            or uuid.UUID(item["destination_id"]) != expected_destination[1].id
        ):
            raise InvalidSalaryAllocationRule(
                "Allocation destination does not match its owned split rule destination."
            )

    existing_execution_id = db.scalar(
        select(SalaryAllocationExecution.id).where(
            SalaryAllocationExecution.salary_receipt_id == receipt.id
        )
    )
    if existing_execution_id is not None:
        return False

    transaction_idempotency_key = f"salary-receipt:{receipt.id}"
    transaction = create_ledger_transaction(
        db,
        receipt.user_id,
        "salary_received",
        description=f"Confirmed salary receipt {receipt.provider_reference}",
        idempotency_key=transaction_idempotency_key,
    )

    if transaction.status == "draft":
        collection = get_or_create_user_account(db, receipt.user_id, "collection_asset")
        unallocated = get_or_create_user_account(db, receipt.user_id, "unallocated_liability")
        add_ledger_entry(db, transaction.id, collection.id, "debit", receipt.amount_kobo)
        add_ledger_entry(db, transaction.id, unallocated.id, "credit", receipt.amount_kobo)
        post_ledger_transaction(db, transaction.id)
    elif transaction.status != "posted":
        raise ValueError("Existing salary ledger transaction is not posted.")

    execution = SalaryAllocationExecution(
        salary_receipt_id=receipt.id,
        user_id=receipt_user.id,
        salary_kobo=result["salary_kobo"],
        total_allocated_kobo=result["total_allocated_kobo"],
        remaining_kobo=result["remaining_kobo"],
        status="ready",
    )
    # The composite FK fk_salary_execution_receipt_user enforces that this
    # execution's user matches the referenced receipt's user at flush time.
    db.add(execution)
    db.flush()

    rules_by_id = {str(rule.id): rule for rule in rules}
    for item in result["allocations"]:
        rule = rules_by_id[item["rule_id"]]
        allocation = SalaryAllocation(
            execution_id=execution.id,
            split_rule_id=rule.id,
            destination_type=item["destination_type"],
            destination_id=destinations[item["rule_id"]][1].id,
            allocation_type=item["allocation_type"],
            priority=rule.priority,
            requested_kobo=item["requested_kobo"],
            available_kobo=item["available_kobo"],
            allocated_kobo=item["allocated_kobo"],
            status=item["status"],
            fulfillment_status="pending" if item["status"] == "allocated" else "skipped",
        )
        db.add(allocation)
        db.flush()
        if item["status"] == "allocated":
            destination = destinations[item["rule_id"]][1]
            if item["destination_type"] == "wallet":
                fulfil_wallet_allocation(db, receipt, execution, allocation, destination)
            else:
                prepare_beneficiary_transfer(db, receipt, execution, allocation, destination)

    receipt.status = "received"
    receipt.received_at = datetime.now(timezone.utc)
    amount_whole, amount_fraction = divmod(receipt.amount_kobo, 100)
    amount = f"NGN {amount_whole:,}.{amount_fraction:02d}"
    enqueue_notification(
        db,
        user_id=receipt_user.id,
        recipient_email=receipt_user.email,
        notification_type="salary_received",
        idempotency_key=f"salary-received:{receipt.id}",
        subject="Salary received",
        message=f"Your salary payment of {amount} has been received and recorded.",
    )
    enqueue_notification(
        db,
        user_id=receipt_user.id,
        recipient_email=receipt_user.email,
        notification_type="salary_allocation_completed",
        idempotency_key=f"salary-allocation-completed:{execution.id}",
        subject="Salary allocation processing complete",
        message=(
            "Allocation processing for your confirmed salary is complete. "
            "Any beneficiary transfers are handled separately and may still be processing."
        ),
    )
    return True
