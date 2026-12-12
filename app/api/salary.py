import logging
import secrets
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from typing import Literal
from fastapi import Query
from app.schemas.history import Page, SalaryReceiptDetail, SalaryReceiptItem
from app.services.history_service import get_salary_receipt_detail, list_salary_receipts

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.kyc import KYC
from app.models.salary_allocation import SalaryAllocationExecution
from app.models.salary_receipt import SalaryReceipt
from app.models.salary_recovery_audit import SalaryReceiptRecoveryAudit
from app.models.webhook_event import WebhookEvent
from app.models.user import User
from app.providers.paystack import (
    PaystackAPIError,
    initialize_transaction,
    verify_transaction,
)
from app.schemas.salary import SalaryPaymentCreate, SalaryPaymentResponse
from app.services.salary_processing import (
    InvalidSalaryAllocationRule,
    InvalidVerifiedSalaryPayment,
    process_confirmed_salary,
    record_verified_paystack_payment,
)
from app.services.allocation_fulfillment import dispatch_receipt_transfers
from app.services.notification_outbox_service import deliver_pending_notifications

router = APIRouter(prefix="/api/v1/salary", tags=["Salary"])
logger = logging.getLogger(__name__)


def _deliver_notifications_safely(db: Session) -> None:
    try:
        deliver_pending_notifications(db)
    except Exception as error:
        logger.warning(
            "Salary notification delivery deferred (%s).",
            type(error).__name__,
        )


@router.post(
    "/payments",
    response_model=SalaryPaymentResponse,
    status_code=status.HTTP_201_CREATED
)
def create_salary_payment(
    payment: SalaryPaymentCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    if current_user.role != "user":
        raise HTTPException(
            status_code=403,
            detail="Only regular user accounts can initiate salary payments."
        )

    kyc = db.query(KYC).filter(
        KYC.user_id == current_user.id
    ).first()

    if not kyc or kyc.status != "approved":
        raise HTTPException(
            status_code=403,
            detail="Approved KYC is required before initiating salary payments."
        )

    amount_kobo = payment.amount_naira * 100
    reference = f"PAY-{secrets.token_urlsafe(24)}"

    receipt = SalaryReceipt(
        user_id=current_user.id,
        provider="paystack",
        provider_reference=reference,
        amount_kobo=amount_kobo,
        currency="NGN",
        status="pending"
    )

    db.add(receipt)
    db.commit()
    db.refresh(receipt)

    try:
        checkout = initialize_transaction(
            email=current_user.email,
            amount_kobo=amount_kobo,
            reference=reference,
            metadata={
                "type": "salary",
                "user_id": str(current_user.id)
            }
        )
    except PaystackAPIError as error:
        receipt.status = "initialization_failed"
        db.commit()
        raise HTTPException(
            status_code=502,
            detail=str(error)
        )

    return SalaryPaymentResponse(
        reference=checkout["reference"],
        authorization_url=checkout["authorization_url"],
        status="pending"
    )


def _salary_receipt_has_processing_result(
    db: Session,
    receipt_id: uuid.UUID,
    user_id: uuid.UUID,
) -> bool:
    received_receipt_id = db.scalar(
        select(SalaryReceipt.id).where(
            SalaryReceipt.id == receipt_id,
            SalaryReceipt.user_id == user_id,
            SalaryReceipt.status == "received",
        )
    )
    execution_id = db.scalar(
        select(SalaryAllocationExecution.id).where(
            SalaryAllocationExecution.salary_receipt_id == receipt_id,
            SalaryAllocationExecution.user_id == user_id,
        )
    )
    return received_receipt_id is not None or execution_id is not None


@router.post("/receipts/{receipt_id}/run-now")
def run_salary_receipt_now(
    receipt_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if current_user.role != "user":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only regular user accounts can process salary receipts.",
        )

    try:
        receipt = db.scalar(
            select(SalaryReceipt)
            .where(
                SalaryReceipt.id == receipt_id,
                SalaryReceipt.user_id == current_user.id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    except SQLAlchemyError as error:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Salary receipt eligibility could not be checked. Retry safely.",
        ) from error
    if receipt is None:
        db.rollback()
        raise HTTPException(status_code=404, detail="Salary receipt not found.")
    if receipt.status == "received":
        db.rollback()
        _deliver_notifications_safely(db)
        return {"status": "already_processed"}
    if (
        receipt.provider != "paystack"
        or receipt.status not in {"pending", "initialization_failed"}
        or receipt.provider_transaction_id is None
        or receipt.provider_verified_at is None
    ):
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only Paystack-verified, unprocessed salary receipts can be run.",
        )

    try:
        existing_execution = db.scalar(
            select(SalaryAllocationExecution.id).where(
                SalaryAllocationExecution.salary_receipt_id == receipt.id
            )
        )
    except SQLAlchemyError as error:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Salary receipt eligibility could not be checked. Retry safely.",
        ) from error
    if existing_execution is not None:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Salary receipt already has an allocation execution.",
        )

    try:
        processed = process_confirmed_salary(
            db,
            receipt.id,
            {"id": receipt.provider_transaction_id},
            expected_user_id=current_user.id,
        )
        if not processed:
            db.rollback()
            _deliver_notifications_safely(db)
            return {"status": "already_processed"}
        db.commit()
    except InvalidSalaryAllocationRule as error:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Salary allocation rules require correction before processing.",
        ) from error
    except (InvalidVerifiedSalaryPayment, ValueError) as error:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Salary receipt is no longer eligible for processing.",
        ) from error
    except IntegrityError as error:
        db.rollback()
        if _salary_receipt_has_processing_result(db, receipt_id, current_user.id):
            _deliver_notifications_safely(db)
            return {"status": "already_processed"}
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Salary processing could not be recorded. Retry safely.",
        ) from error
    except SQLAlchemyError as error:
        db.rollback()
        if _salary_receipt_has_processing_result(db, receipt_id, current_user.id):
            _deliver_notifications_safely(db)
            return {"status": "already_processed"}
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Salary processing could not be recorded. Retry safely.",
        ) from error

    try:
        transfer_statuses = dispatch_receipt_transfers(db, receipt.id)
    except SQLAlchemyError as error:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Salary was processed, but transfer dispatch status could not be "
                "retrieved. Check the receipt before retrying."
            ),
        ) from error
    _deliver_notifications_safely(db)
    return {
        "status": "success",
        "message": "Verified salary receipt was processed.",
        "transfer_statuses": transfer_statuses,
    }


@router.post("/admin/receipts/{receipt_id}/reprocess")
def reprocess_confirmed_salary_receipt(
    receipt_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator access is required.",
        )

    receipt = db.scalar(
        select(SalaryReceipt).where(SalaryReceipt.id == receipt_id)
    )
    if receipt is None:
        raise HTTPException(status_code=404, detail="Salary receipt not found.")

    recovery_audit = SalaryReceiptRecoveryAudit(
        salary_receipt_id=receipt.id,
        admin_user_id=current_user.id,
        status="started",
    )
    db.add(recovery_audit)
    db.commit()
    recovery_audit_id = recovery_audit.id

    if receipt.status == "received":
        _complete_recovery_audit(db, recovery_audit_id, "duplicate")
        dispatch_receipt_transfers(db, receipt.id)
        return {"status": "duplicate"}
    if (
        receipt.provider != "paystack"
        or receipt.status != "pending"
        or receipt.provider_transaction_id is None
        or receipt.provider_verified_at is None
    ):
        _complete_recovery_audit(
            db,
            recovery_audit_id,
            "failed",
            failure_code="receipt_not_recoverable",
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only pending receipts with recorded successful Paystack verification can be reprocessed.",
        )

    try:
        processed = process_confirmed_salary(
            db,
            receipt.id,
            {"id": receipt.provider_transaction_id},
        )
        if not processed:
            db.rollback()
            _complete_recovery_audit(db, recovery_audit_id, "duplicate")
            dispatch_receipt_transfers(db, receipt.id)
            return {"status": "duplicate"}

        event = db.scalar(
            select(WebhookEvent).where(
                WebhookEvent.provider == "paystack",
                WebhookEvent.event_id == receipt.provider_reference,
            )
        )
        if event is None:
            event = WebhookEvent(
                provider="paystack",
                event_id=receipt.provider_reference,
                event_type="charge.success",
            )
            db.add(event)
        event.status = "processed"
        event.processed_at = datetime.now(timezone.utc)
        recovery_audit = db.get(SalaryReceiptRecoveryAudit, recovery_audit_id)
        recovery_audit.status = "succeeded"
        recovery_audit.completed_at = datetime.now(timezone.utc)
        db.commit()
    except (InvalidSalaryAllocationRule, InvalidVerifiedSalaryPayment) as error:
        db.rollback()
        _complete_recovery_audit(
            db,
            recovery_audit_id,
            "failed",
            failure_code="invalid_recovery_state",
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Salary receipt could not be reprocessed; verify its payment evidence and allocation rules.",
        ) from error
    except IntegrityError:
        db.rollback()
        completed_result = _recovery_result_after_rollback(
            db, receipt_id, recovery_audit_id
        )
        if completed_result is not None:
            return completed_result
        _complete_recovery_audit(
            db,
            recovery_audit_id,
            "failed",
            failure_code="database_conflict",
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Salary receipt reprocessing could not be recorded. Retry safely.",
        )
    except Exception as error:
        db.rollback()
        completed_result = _recovery_result_after_rollback(
            db, receipt_id, recovery_audit_id
        )
        if completed_result is not None:
            return completed_result
        _complete_recovery_audit(
            db,
            recovery_audit_id,
            "failed",
            failure_code="processing_error",
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Salary receipt reprocessing failed. Retry safely.",
        ) from error

    dispatch_receipt_transfers(db, receipt.id)
    return {"status": "success", "message": "Verified salary receipt was processed."}


@router.post("/admin/receipts/{receipt_id}/reconcile")
def reconcile_salary_receipt(
    receipt_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Check the existing Paystack reference without initializing a payment."""
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator access is required.",
        )

    receipt = db.scalar(select(SalaryReceipt).where(SalaryReceipt.id == receipt_id))
    if receipt is None:
        raise HTTPException(status_code=404, detail="Salary receipt not found.")

    audit = SalaryReceiptRecoveryAudit(
        salary_receipt_id=receipt.id,
        admin_user_id=current_user.id,
        status="started",
    )
    db.add(audit)
    db.commit()
    audit_id = audit.id

    receipt = db.scalar(
        select(SalaryReceipt)
        .where(SalaryReceipt.id == receipt_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if receipt is None:
        _complete_recovery_audit(db, audit_id, "failed", "receipt_missing")
        raise HTTPException(status_code=404, detail="Salary receipt not found.")
    if receipt.status == "received":
        _complete_recovery_audit(db, audit_id, "duplicate")
        return {"status": "duplicate"}
    if receipt.provider != "paystack" or receipt.status not in {
        "pending", "initialization_failed"
    }:
        _complete_recovery_audit(db, audit_id, "failed", "receipt_not_reconcilable")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only unresolved Paystack salary receipts can be reconciled.",
        )

    reference = receipt.provider_reference
    try:
        verified = verify_transaction(reference)
    except Exception as error:
        db.rollback()
        _complete_recovery_audit(db, audit_id, "failed", "provider_unavailable")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Paystack status is unavailable; retry reconciliation later.",
        ) from error

    if not isinstance(verified, dict):
        _complete_recovery_audit(db, audit_id, "failed", "malformed_provider_response")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Paystack returned an incomplete status; retry reconciliation later.",
        )

    transaction_id_value = verified.get("id")
    transaction_id = (
        str(transaction_id_value)
        if transaction_id_value is not None and not isinstance(transaction_id_value, bool)
        else None
    )
    if not transaction_id or not transaction_id.strip():
        _complete_recovery_audit(db, audit_id, "failed", "malformed_provider_response")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Paystack returned an incomplete status; retry reconciliation later.",
        )
    if (
        verified.get("reference") != reference
        or verified.get("amount") != receipt.amount_kobo
        or receipt.currency != "NGN"
        or verified.get("currency") != receipt.currency
        or (
            receipt.provider_transaction_id is not None
            and receipt.provider_transaction_id != transaction_id
        )
    ):
        _complete_recovery_audit(db, audit_id, "failed", "verification_mismatch")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Paystack verification did not match the salary receipt.",
        )

    provider_status = verified.get("status")
    if not isinstance(provider_status, str):
        _complete_recovery_audit(db, audit_id, "failed", "malformed_provider_response")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Paystack returned an incomplete status; retry reconciliation later.",
        )
    provider_status = provider_status.lower()

    if provider_status in {"pending", "processing", "ongoing"}:
        receipt.status = "pending"
        _complete_recovery_audit(db, audit_id, "failed", "provider_pending")
        return {"status": "pending", "message": "Payment is not yet complete."}

    if provider_status in {"failed", "abandoned"}:
        # A previous successful verification must never be overwritten by a
        # conflicting later response.
        if receipt.provider_verified_at is not None:
            _complete_recovery_audit(db, audit_id, "failed", "conflicting_verification")
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Paystack status conflicts with previously verified payment evidence.",
            )
        receipt.status = "failed"
        audit = db.get(SalaryReceiptRecoveryAudit, audit_id)
        audit.status = "failed"
        audit.failure_code = "verified_terminal_payment_failure"
        audit.completed_at = datetime.now(timezone.utc)
        db.commit()
        return {"status": "failed", "message": "Paystack verified a terminal payment failure."}

    if provider_status != "success":
        _complete_recovery_audit(db, audit_id, "failed", "provider_outcome_uncertain")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Paystack returned an unresolved status; retry reconciliation later.",
        )

    try:
        was_verified = record_verified_paystack_payment(db, receipt.id, verified)
        if not was_verified:
            db.rollback()
            _complete_recovery_audit(db, audit_id, "duplicate")
            return {"status": "duplicate"}

        was_processed = process_confirmed_salary(db, receipt.id, verified)
        if not was_processed:
            db.rollback()
            _complete_recovery_audit(db, audit_id, "duplicate")
            return {"status": "duplicate"}

        event = db.scalar(
            select(WebhookEvent).where(
                WebhookEvent.provider == "paystack",
                WebhookEvent.event_id == reference,
            )
        )
        if event is None:
            event = WebhookEvent(
                provider="paystack",
                event_id=reference,
                event_type="charge.success",
            )
            db.add(event)
        event.status = "processed"
        event.processed_at = datetime.now(timezone.utc)
        audit = db.get(SalaryReceiptRecoveryAudit, audit_id)
        audit.status = "succeeded"
        audit.completed_at = datetime.now(timezone.utc)
        db.commit()
    except (InvalidSalaryAllocationRule, InvalidVerifiedSalaryPayment) as error:
        db.rollback()
        _complete_recovery_audit(db, audit_id, "failed", "invalid_reconciliation_state")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Verified payment could not be processed; review the receipt and allocation rules.",
        ) from error
    except IntegrityError:
        db.rollback()
        completed = db.scalar(
            select(SalaryReceipt).where(
                SalaryReceipt.id == receipt_id,
                SalaryReceipt.status == "received",
            )
        )
        if completed is not None:
            _complete_recovery_audit(db, audit_id, "duplicate")
            return {"status": "duplicate"}
        _complete_recovery_audit(db, audit_id, "failed", "database_conflict")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Reconciliation could not be recorded; retry safely.",
        )
    except Exception as error:
        db.rollback()
        completed = db.scalar(
            select(SalaryReceipt).where(
                SalaryReceipt.id == receipt_id,
                SalaryReceipt.status == "received",
            )
        )
        if completed is not None:
            _complete_recovery_audit(db, audit_id, "duplicate")
            return {"status": "duplicate"}
        _complete_recovery_audit(db, audit_id, "failed", "processing_error")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Reconciliation failed; retry safely.",
        ) from error

    return {"status": "success", "message": "Verified salary receipt was processed."}


def _complete_recovery_audit(
    db: Session,
    audit_id: uuid.UUID,
    outcome: str,
    failure_code: str | None = None,
) -> None:
    audit = db.get(SalaryReceiptRecoveryAudit, audit_id)
    if audit is None:
        raise RuntimeError("Salary recovery audit record was not found.")
    audit.status = outcome
    audit.failure_code = failure_code
    audit.completed_at = datetime.now(timezone.utc)
    db.commit()


def _recovery_result_after_rollback(
    db: Session,
    receipt_id: uuid.UUID,
    audit_id: uuid.UUID,
) -> dict | None:
    completed_receipt = db.scalar(
        select(SalaryReceipt).where(
            SalaryReceipt.id == receipt_id,
            SalaryReceipt.status == "received",
        )
    )
    if completed_receipt is None:
        return None

    audit = db.get(SalaryReceiptRecoveryAudit, audit_id)
    if audit is not None and audit.status == "succeeded":
        return {
            "status": "success",
            "message": "Verified salary receipt was processed.",
        }

    _complete_recovery_audit(db, audit_id, "duplicate")
    return {"status": "duplicate"}


@router.get("/receipts", response_model=Page[SalaryReceiptItem])
def list_my_salary_receipts(
    status_filter: Literal["pending", "received", "initialization_failed", "failed"] | None = Query(
        default=None, alias="status"
    ),
    eligible_only: bool = Query(default=False),
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if start_at and end_at and start_at > end_at:
        raise HTTPException(status_code=422, detail="start_at must be before or equal to end_at.")
    items, total = list_salary_receipts(
        db, user_id=current_user.id, status=status_filter,
        start_at=start_at, end_at=end_at, eligible_only=eligible_only,
        limit=limit, offset=offset,
    )
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/receipts/{receipt_id}", response_model=SalaryReceiptDetail)
def get_my_salary_receipt(
    receipt_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    receipt = get_salary_receipt_detail(db, receipt_id, user_id=current_user.id)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Salary receipt not found.")
    return receipt
