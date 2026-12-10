import hashlib
import hmac
import json
import os
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.salary_receipt import SalaryReceipt
from app.models.webhook_event import WebhookEvent
from app.providers.paystack import PaystackAPIError, verify_transaction

router = APIRouter(tags=["Paystack Webhooks"])


@router.post("/api/v1/webhooks/paystack")
async def handle_paystack_webhook(
    request: Request,
    db: Session = Depends(get_db),
    paystack_signature: str | None = Header(
        default=None,
        alias="x-paystack-signature"
    )
):
    secret = os.getenv("PAYSTACK_SECRET_KEY")

    if not secret or not paystack_signature:
        raise HTTPException(status_code=401, detail="Invalid webhook signature.")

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

    if payload.get("event") != "charge.success":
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

    existing_event = db.query(WebhookEvent).filter(
        WebhookEvent.provider == "paystack",
        WebhookEvent.event_id == str(reference)
    ).first()

    if existing_event and existing_event.status == "processed":
        return {"status": "duplicate"}

    if receipt.status == "received":
        return {"status": "duplicate"}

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

    receipt.status = "received"
    receipt.provider_transaction_id = str(verified["id"])
    receipt.received_at = datetime.now(timezone.utc)

    webhook_event = WebhookEvent(
        provider="paystack",
        event_id=str(reference),
        event_type="charge.success",
        status="processed",
        processed_at=datetime.now(timezone.utc)
    )

    db.add(webhook_event)

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Payment event could not be recorded. Please retry."
        )

    return {"status": "success", "message": "Salary payment verified."}
