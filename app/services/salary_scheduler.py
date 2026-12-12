"""Scheduled recovery for verified salary allocations and unfinished transfers."""
import logging
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.beneficiary_transfer import BeneficiaryTransfer
from app.models.salary_allocation import SalaryAllocationExecution
from app.models.salary_receipt import SalaryReceipt
from app.services.allocation_fulfillment import dispatch_receipt_transfers
from app.services.history_service import list_eligible_salary_receipt_batch
from app.services.notification_outbox_service import deliver_pending_notifications
from app.services.salary_processing import (
    InvalidSalaryAllocationRule,
    InvalidVerifiedSalaryPayment,
    process_confirmed_salary,
)


logger = logging.getLogger(__name__)
TRANSFER_RETRYABLE_STATUSES = ("pending", "processing", "uncertain")


def _receipt_has_execution(db: Session, receipt_id: UUID) -> bool:
    return db.scalar(
        select(SalaryAllocationExecution.id).where(
            SalaryAllocationExecution.salary_receipt_id == receipt_id
        )
    ) is not None


def _unfinished_transfer_receipt_ids(
    db: Session,
    *,
    exclude_ids: set[UUID],
    limit: int,
) -> list[UUID]:
    statement = (
        select(
            BeneficiaryTransfer.salary_receipt_id,
            func.min(BeneficiaryTransfer.updated_at).label("oldest_updated_at"),
        )
        .join(SalaryReceipt, SalaryReceipt.id == BeneficiaryTransfer.salary_receipt_id)
        .where(
            SalaryReceipt.status == "received",
            BeneficiaryTransfer.status.in_(TRANSFER_RETRYABLE_STATUSES),
        )
        .group_by(BeneficiaryTransfer.salary_receipt_id)
        .order_by("oldest_updated_at", BeneficiaryTransfer.salary_receipt_id)
        .limit(limit)
    )
    if exclude_ids:
        statement = statement.where(
            BeneficiaryTransfer.salary_receipt_id.not_in(exclude_ids)
        )
    return [row[0] for row in db.execute(statement).all()]


def run_scheduled_salary_processing(
    db: Session,
    *,
    receipt_batch_size: int = 100,
    transfer_batch_size: int = 100,
) -> dict[str, int]:
    """Process verified unallocated receipts and recover unfinished transfers.

    Every receipt is read once per run using a stable keyset cursor. Processing
    and transfer idempotency are enforced by the existing database constraints
    and row locks, not by this job's lifetime.
    """
    if db.in_transaction():
        raise RuntimeError(
            "The salary scheduler requires a fresh, exclusively owned SQLAlchemy session."
        )
    if receipt_batch_size < 1 or transfer_batch_size < 1:
        raise ValueError("Batch sizes must be positive.")

    result = {
        "processed_receipts": 0,
        "already_processed": 0,
        "failed_receipts": 0,
        "transfer_receipts_checked": 0,
        "uncertain_transfers": 0,
        "notifications_sent": 0,
        "notifications_retrying": 0,
        "notifications_failed": 0,
        "notification_stale_claims": 0,
        "notification_dispatch_errors": 0,
    }
    processed_receipt_ids: set[UUID] = set()
    cursor_id: UUID | None = None

    while True:
        receipts = list_eligible_salary_receipt_batch(
            db,
            after_id=cursor_id,
            limit=receipt_batch_size,
        )
        if not receipts:
            break
        cursor_id = receipts[-1].id

        for receipt in receipts:
            try:
                processed = process_confirmed_salary(
                    db,
                    receipt.id,
                    {"id": receipt.provider_transaction_id},
                )
                if not processed:
                    db.rollback()
                    result["already_processed"] += 1
                    continue
                db.commit()
            except (InvalidSalaryAllocationRule, InvalidVerifiedSalaryPayment, ValueError) as error:
                db.rollback()
                result["failed_receipts"] += 1
                logger.warning(
                    "Scheduled salary receipt deferred (%s).",
                    type(error).__name__,
                )
                continue
            except IntegrityError as error:
                db.rollback()
                if _receipt_has_execution(db, receipt.id):
                    result["already_processed"] += 1
                    continue
                result["failed_receipts"] += 1
                logger.warning(
                    "Scheduled salary receipt conflicted with stored data (%s).",
                    type(error).__name__,
                )
                continue
            except SQLAlchemyError:
                db.rollback()
                raise

            processed_receipt_ids.add(receipt.id)
            result["processed_receipts"] += 1
            transfer_statuses = dispatch_receipt_transfers(db, receipt.id)
            result["transfer_receipts_checked"] += 1
            result["uncertain_transfers"] += transfer_statuses.count("uncertain")

    handled_transfer_receipts = set(processed_receipt_ids)
    while True:
        receipt_ids = _unfinished_transfer_receipt_ids(
            db,
            exclude_ids=handled_transfer_receipts,
            limit=transfer_batch_size,
        )
        if not receipt_ids:
            break
        for receipt_id in receipt_ids:
            handled_transfer_receipts.add(receipt_id)
            transfer_statuses = dispatch_receipt_transfers(db, receipt_id)
            result["transfer_receipts_checked"] += 1
            result["uncertain_transfers"] += transfer_statuses.count("uncertain")

    # All salary and transfer work is committed before the independent
    # notification-delivery sessions start.
    db.rollback()
    try:
        notification_result = deliver_pending_notifications(db)
    except Exception as error:
        logger.warning(
            "Notification outbox delivery deferred (%s).",
            type(error).__name__,
        )
        result["notification_dispatch_errors"] += 1
    else:
        result["notifications_sent"] = notification_result["sent"]
        result["notifications_retrying"] = notification_result["retrying"]
        result["notifications_failed"] = notification_result["failed"]
        result["notification_stale_claims"] = notification_result["stale_claims"]

    return result


def main() -> int:
    from app.core.database import SessionLocal

    try:
        with SessionLocal() as db:
            result = run_scheduled_salary_processing(db)
    except SQLAlchemyError as error:
        logger.error("Scheduled salary job stopped (%s).", type(error).__name__)
        return 1

    print(
        "Scheduled salary job: "
        f"processed={result['processed_receipts']} "
        f"already_processed={result['already_processed']} "
        f"failed={result['failed_receipts']} "
        f"transfer_receipts_checked={result['transfer_receipts_checked']} "
        f"uncertain_transfers={result['uncertain_transfers']} "
        f"notifications_sent={result['notifications_sent']} "
        f"notifications_retrying={result['notifications_retrying']} "
        f"notifications_failed={result['notifications_failed']} "
        f"notification_dispatch_errors={result['notification_dispatch_errors']}"
    )
    return 1 if result["failed_receipts"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
