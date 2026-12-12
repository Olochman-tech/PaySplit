import logging
import hashlib
import hmac
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.paystack_config import (
    PaystackConfigurationError,
    get_paystack_secret_key,
)
from app.models.salary_receipt import SalaryReceipt
from app.models.webhook_event import WebhookEvent
from app.providers.paystack import PaystackAPIError, verify_transaction, verify_transfer
from app.services.salary_processing import (
    InvalidSalaryAllocationRule,
    InvalidVerifiedSalaryPayment,
    process_confirmed_salary,
    record_verified_paystack_payment,
)
from app.services.allocation_fulfillment import (
    dispatch_receipt_transfers,
    process_transfer_webhook,
)
from app.services.notification_outbox_service import deliver_pending_notifications

router = APIRouter(tags=["Paystack Webhooks"])
logger = logging.getLogger(__name__)


def _deliver_notifications_safely(db: Session) -> None:
    try:
        deliver_pending_notifications(db)
    except Exception as error:
        logger.warning(
            "Paystack notification delivery deferred (%s).",
            type(error).__name__,
        )


@router.post("/api/v1/webhooks/paystack")
async def handle_paystack_webhook(
    request: Request,
    db: Session = Depends(get_db),
    paystack_signature: str | None = Header(
        default=None,
        alias="x-paystack-signature"
    )
):
    if not paystack_signature:
        raise HTTPException(status_code=401, detail="Invalid webhook signature.")

    try:
        secret = get_paystack_secret_key()
    except PaystackConfigurationError as error:
        raise HTTPException(
            status_code=401,
            detail="Invalid webhook signature.",
        ) from error

    body = await request.body()
    expected_signature = hmac.new(
        secret.encode("utf-8"),
        body,
        hashlib.sha512
    ).hexdigest()

    if not hmac.compare_digest(expected_signature, paystack_signature):
        raise HTTPException(status_code=401, detail="Invalid webhook signature.")

    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="Invalid webhook payload.")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid webhook payload.")

    event_type = payload.get("event")
    if not isinstance(event_type, str):
        raise HTTPException(status_code=400, detail="Invalid webhook event type.")
    if event_type in {"transfer.success", "transfer.failed", "transfer.reversed"}:
        event_data = payload.get("data")
        reference = event_data.get("reference") if isinstance(event_data, dict) else None
        if not isinstance(reference, str) or not reference:
            raise HTTPException(status_code=400, detail="Missing transfer reference.")
        try:
            verified_transfer = verify_transfer(reference)
        except PaystackAPIError as error:
            raise HTTPException(
                status_code=503,
                detail="Could not verify the Paystack transfer status.",
            ) from error
        try:
            outcome = process_transfer_webhook(
                db, event_type, reference, verified_transfer
            )
        except ValueError as error:
            db.rollback()
            raise HTTPException(
                status_code=400,
                detail="Verified transfer does not match the recorded allocation.",
            ) from error
        except IntegrityError as error:
            db.rollback()
            existing = db.scalar(
                select(WebhookEvent).where(
                    WebhookEvent.provider == "paystack",
                    WebhookEvent.event_id == f"{event_type}:{reference}",
                    WebhookEvent.status == "processed",
                )
            )
            if existing is not None:
                _deliver_notifications_safely(db)
                return {"status": "duplicate"}
            raise HTTPException(
                status_code=503,
                detail="Transfer status could not be recorded. Retry the webhook.",
            ) from error
        except Exception as error:
            db.rollback()
            raise HTTPException(
                status_code=503,
                detail="Transfer status could not be recorded. Retry the webhook.",
            ) from error
        if outcome != "ignored":
            _deliver_notifications_safely(db)
        return {"status": outcome}

    if event_type != "charge.success":
        return {"status": "ignored"}

    event_data = payload.get("data") or {}
    reference = event_data.get("reference")
    event_transaction_id = event_data.get("id")

    if not reference or not event_transaction_id:
        raise HTTPException(status_code=400, detail="Missing transaction details.")

    receipt = db.query(SalaryReceipt).filter(
        SalaryReceipt.provider == "paystack",
        SalaryReceipt.provider_reference == reference
    ).first()

    if receipt is None:
        return {"status": "ignored", "message": "Unknown payment reference."}
    if receipt.status == "received":
        dispatch_receipt_transfers(db, receipt.id)
        _deliver_notifications_safely(db)
        return {"status": "duplicate"}

    # Provider verification happens before the transaction. Its evidence is
    # persisted under a receipt lock so an admin can safely recover processing
    # if a split rule is invalid.
    try:
        verified = verify_transaction(reference)
    except PaystackAPIError:
        raise HTTPException(
            status_code=502,
            detail="Could not verify the payment with Paystack."
        )

    if (
        verified.get("status") != "success"
        or verified.get("reference") != reference
        or verified.get("amount") != receipt.amount_kobo
        or verified.get("currency") != "NGN"
        or str(verified.get("id")) != str(event_transaction_id)
    ):
        raise HTTPException(
            status_code=400,
            detail="Paystack transaction verification did not match the salary receipt."
        )

    receipt_id = receipt.id
    try:
        was_verified = record_verified_paystack_payment(db, receipt_id, verified)
        if not was_verified:
            db.rollback()
            _deliver_notifications_safely(db)
            return {"status": "duplicate"}
    except InvalidVerifiedSalaryPayment as error:
        db.rollback()
        raise HTTPException(
            status_code=400,
            detail="Verified payment does not match the salary receipt.",
        ) from error
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Provider transaction is already linked to another receipt.",
        ) from error
    except Exception as error:
        db.rollback()
        raise HTTPException(
            status_code=503,
            detail="Payment verification could not be recorded. Please retry.",
        ) from error

    try:
        was_processed = process_confirmed_salary(db, receipt_id, verified)
        if not was_processed:
            db.rollback()
            _deliver_notifications_safely(db)
            return {"status": "duplicate"}

        webhook_event = db.scalar(
            select(WebhookEvent).where(
                WebhookEvent.provider == "paystack",
                WebhookEvent.event_id == str(reference),
            )
        )
        if webhook_event is None:
            webhook_event = WebhookEvent(
                provider="paystack",
                event_id=str(reference),
                event_type="charge.success",
            )
            db.add(webhook_event)
        webhook_event.status = "processed"
        webhook_event.processed_at = datetime.now(timezone.utc)
        db.commit()
    except InvalidSalaryAllocationRule as error:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Salary allocation rules require correction before processing.",
        ) from error
    except IntegrityError:
        db.rollback()
        # A concurrent webhook may have committed while this transaction was
        # attempting the same receipt, event, or idempotency key.
        refreshed_receipt = db.scalar(
            select(SalaryReceipt).where(
                SalaryReceipt.id == receipt_id,
                SalaryReceipt.status == "received",
            )
        )
        if refreshed_receipt is not None:
            _deliver_notifications_safely(db)
            return {"status": "duplicate"}
        raise HTTPException(
            status_code=503,
            detail="Payment processing could not be recorded. Please retry."
        )
    except Exception as error:
        db.rollback()
        raise HTTPException(
            status_code=503,
            detail="Payment processing failed. Please retry."
        ) from error

    dispatch_receipt_transfers(db, receipt_id)
    _deliver_notifications_safely(db)
    return {"status": "success", "message": "Salary payment verified and recorded."}
