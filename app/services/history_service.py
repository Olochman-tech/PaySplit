from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.beneficiary import Beneficiary
from app.models.salary_allocation import SalaryAllocation, SalaryAllocationExecution
from app.models.salary_receipt import SalaryReceipt
from app.models.wallet import Wallet


def _eligible_salary_receipt_filters():
    has_execution = (
        select(SalaryAllocationExecution.id)
        .where(SalaryAllocationExecution.salary_receipt_id == SalaryReceipt.id)
        .exists()
    )
    return (
        SalaryReceipt.provider == "paystack",
        SalaryReceipt.status.in_(("pending", "initialization_failed")),
        SalaryReceipt.provider_verified_at.is_not(None),
        SalaryReceipt.provider_transaction_id.is_not(None),
        ~has_execution,
    )


def list_salary_receipts(
    db: Session, *, user_id=None, status=None, start_at=None, end_at=None,
    eligible_only=False, limit=50, offset=0,
):
    statement = select(SalaryReceipt)
    if user_id is not None:
        statement = statement.where(SalaryReceipt.user_id == user_id)
    if status:
        statement = statement.where(SalaryReceipt.status == status)
    if eligible_only:
        statement = statement.where(*_eligible_salary_receipt_filters())
    if start_at:
        statement = statement.where(SalaryReceipt.created_at >= start_at)
    if end_at:
        statement = statement.where(SalaryReceipt.created_at <= end_at)
    total = int(db.scalar(select(func.count()).select_from(statement.subquery())) or 0)
    items = db.scalars(
        statement.order_by(SalaryReceipt.created_at.desc(), SalaryReceipt.id.desc())
        .limit(limit).offset(offset)
    ).all()
    return items, total


def list_eligible_salary_receipt_batch(
    db: Session,
    *,
    after_id=None,
    limit=100,
):
    statement = select(SalaryReceipt).where(*_eligible_salary_receipt_filters())
    if after_id is not None:
        statement = statement.where(SalaryReceipt.id > after_id)
    return list(
        db.scalars(
            statement.order_by(SalaryReceipt.id).limit(limit)
        ).all()
    )


def get_salary_receipt_detail(db: Session, receipt_id, *, user_id=None):
    statement = select(SalaryReceipt).where(SalaryReceipt.id == receipt_id)
    if user_id is not None:
        statement = statement.where(SalaryReceipt.user_id == user_id)
    receipt = db.scalar(statement)
    if receipt is None:
        return None

    execution = db.scalar(select(SalaryAllocationExecution).where(
        SalaryAllocationExecution.salary_receipt_id == receipt.id
    ))
    allocations = []
    if execution is not None:
        rows = db.scalars(
            select(SalaryAllocation)
            .where(SalaryAllocation.execution_id == execution.id)
            .order_by(SalaryAllocation.priority, SalaryAllocation.created_at, SalaryAllocation.id)
        ).all()
        for allocation in rows:
            label = "Destination unavailable"
            last4 = None
            if allocation.destination_type == "wallet":
                destination = db.scalar(select(Wallet).where(
                    Wallet.id == allocation.destination_id,
                    Wallet.user_id == receipt.user_id,
                ))
                if destination:
                    label = destination.name
            elif allocation.destination_type == "beneficiary":
                destination = db.scalar(select(Beneficiary).where(
                    Beneficiary.id == allocation.destination_id,
                    Beneficiary.user_id == receipt.user_id,
                ))
                if destination:
                    label = destination.name
                    last4 = destination.account_number_last4
            allocations.append({
                "id": allocation.id,
                "split_rule_id": allocation.split_rule_id,
                "destination_type": allocation.destination_type,
                "destination_id": allocation.destination_id,
                "destination_label": label,
                "destination_account_last4": last4,
                "allocation_type": allocation.allocation_type,
                "priority": allocation.priority,
                "requested_kobo": allocation.requested_kobo,
                "allocated_kobo": allocation.allocated_kobo,
                "status": allocation.status,
                "fulfillment_status": allocation.fulfillment_status,
            })
    return {**receipt.__dict__, "allocations": allocations}
