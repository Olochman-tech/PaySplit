
import json

from datetime import datetime, timezone

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Request,
    status
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.kyc import KYC
from app.models.webhook_event import WebhookEvent
from app.schemas.kyc import KYCStatus
from app.services.bytid_service import (
    get_kyc_request,
    BytidAPIError
)
from app.services.bytid_webhook_service import (
    verify_webhook_signature
)


router = APIRouter(
    prefix="/api/v1/webhooks",
    tags=["Provider Webhooks"]
)


ALLOWED_KYC_TRANSITIONS = {
    KYCStatus.IN_PROGRESS.value: {
        KYCStatus.PENDING_REVIEW.value,
        KYCStatus.APPROVED.value,
        KYCStatus.REJECTED.value,
        KYCStatus.ACTION_REQUIRED.value
    },
    KYCStatus.PENDING_REVIEW.value: {
        KYCStatus.APPROVED.value,
        KYCStatus.REJECTED.value,
        KYCStatus.ACTION_REQUIRED.value
    },
    KYCStatus.ACTION_REQUIRED.value: {
        KYCStatus.PENDING_REVIEW.value,
        KYCStatus.APPROVED.value,
        KYCStatus.REJECTED.value
    },
    KYCStatus.APPROVED.value: set(),
    KYCStatus.REJECTED.value: set(),
    KYCStatus.NOT_STARTED.value: set(),
    KYCStatus.REVERIFICATION_REQUIRED.value: set()
}


def determine_kyc_result(provider_result: dict) -> str:

    verification = provider_result.get("verification") or {}
    face_match = verification.get("face_match") or {}
    liveness = provider_result.get("liveness") or {}

    if (
        provider_result.get("outcome") == "verified"
        and verification.get("status") == "verified"
        and face_match.get("status") == "matched"
        and face_match.get("liveness") == "passed"
        and liveness.get("status") == "passed"
    ):
        return KYCStatus.APPROVED.value

    if (
        provider_result.get("outcome") == "rejected"
        or verification.get("status") == "rejected"
    ):
        return KYCStatus.REJECTED.value

    if (
        provider_result.get("outcome") == "action_required"
        or verification.get("status") == "action_required"
    ):
        return KYCStatus.ACTION_REQUIRED.value

    return KYCStatus.PENDING_REVIEW.value


@router.post("/bytid")
async def receive_bytid_webhook(
    request: Request,
    db: Session = Depends(get_db),
    signature: str | None = Header(
        default=None,
        alias="Bytid-Signature"
    ),
    event_id: str | None = Header(
        default=None,
        alias="Bytid-Event-Id"
    ),
    event_type: str | None = Header(
        default=None,
        alias="Bytid-Event"
    )
):
    raw_body = await request.body()

    if not signature or not event_id or not event_type:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Required webhook headers are missing."
        )

    if not verify_webhook_signature(raw_body, signature):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid webhook signature."
        )

    try:
        payload = json.loads(raw_body)

    except (ValueError, UnicodeDecodeError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid webhook payload."
        )

    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid webhook payload."
        )

    if payload.get("type") != event_type:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook event type mismatch."
        )

    payload_event_id = payload.get("id")

    if payload_event_id and payload_event_id != event_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook event ID mismatch."
        )

    provider_request_id = None

    if event_type == "kyc.completed":
        data = payload.get("data")

        if not isinstance(data, dict):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="KYC event data is missing."
            )

        provider_request_id = data.get("id")

        if (
            not isinstance(provider_request_id, str)
            or not provider_request_id
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Provider request ID is missing."
            )

    existing_event = db.scalar(
        select(WebhookEvent).where(
            WebhookEvent.provider == "bytid",
            WebhookEvent.event_id == event_id
        )
    )

    if existing_event is not None:

        if existing_event.status in {"processed", "ignored"}:
            return {
                "received": True,
                "duplicate": True
            }

        webhook_event = existing_event

    else:
        webhook_event = WebhookEvent(
            provider="bytid",
            event_id=event_id,
            event_type=event_type,
            status="received"
        )

        db.add(webhook_event)

        try:
            db.commit()

        except IntegrityError:
            db.rollback()

            webhook_event = db.scalar(
                select(WebhookEvent).where(
                    WebhookEvent.provider == "bytid",
                    WebhookEvent.event_id == event_id
                )
            )

            if webhook_event is None:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Could not save webhook event."
                )

            if webhook_event.status in {"processed", "ignored"}:
                return {
                    "received": True,
                    "duplicate": True
                }

        except Exception:
            db.rollback()

            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Could not save webhook event."
            )

    if event_type != "kyc.completed":
        webhook_event.status = "ignored"
        webhook_event.processed_at = datetime.now(timezone.utc)

        try:
            db.commit()

        except Exception:
            db.rollback()

            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Could not save webhook event."
            )

        return {
            "received": True,
            "ignored": True
        }

    try:
        provider_result = get_kyc_request(
            provider_request_id
        )

    except BytidAPIError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not retrieve the verification result."
        )

    if not isinstance(provider_result, dict):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Invalid verification result from provider."
        )

    verification = provider_result.get("verification") or {}

    if not isinstance(verification, dict):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Invalid verification data from provider."
        )

    face_match = verification.get("face_match") or {}
    liveness = provider_result.get("liveness") or {}

    if not isinstance(face_match, dict) or not isinstance(liveness, dict):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Invalid liveness data from provider."
        )

    kyc_record = db.scalar(
        select(KYC).where(
            KYC.provider == "bytid",
            KYC.provider_reference == provider_request_id
        )
    )

    if kyc_record is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="KYC record not found. Webhook can be retried."
        )

    proposed_status = determine_kyc_result(provider_result)

    current_status = kyc_record.status

    allowed_transitions = ALLOWED_KYC_TRANSITIONS.get(
        current_status,
        set()
    )

    if proposed_status in allowed_transitions:
        kyc_record.status = proposed_status
        kyc_record.reviewed_at = datetime.now(timezone.utc)

    webhook_event.status = "processed"
    webhook_event.processed_at = datetime.now(timezone.utc)

    try:
        db.commit()

    except Exception:
        db.rollback()

        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not save the verification result."
        )

    return {
        "received": True,
        "processed": True,
        "kyc_status": kyc_record.status
    }
