 
import uuid

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.kyc import KYC
from app.schemas.kyc import KYCSubmission, KYCStatus
from app.services.bytid_service import (
    create_kyc_request,
    BytidAPIError
)


def get_kyc_record(
    db: Session,
    user_id
) -> KYC | None:

    return db.scalar(
        select(KYC).where(KYC.user_id == user_id)
    )


def start_kyc_verification(
    db: Session,
    user_id,
    submission: KYCSubmission
) -> tuple[KYC, str]:

    kyc_record = get_kyc_record(db, user_id)

    if kyc_record is not None:
        if kyc_record.status not in [
            KYCStatus.NOT_STARTED.value,
            KYCStatus.ACTION_REQUIRED.value,
            KYCStatus.REVERIFICATION_REQUIRED.value
        ]:
            raise ValueError(
                "A verification request is already active or completed."
            )

    reference = f"paysplit-{uuid.uuid4().hex}"

    try:
        provider_result = create_kyc_request(
            reference=reference,
            document_type=submission.document_type.value
        )

        if kyc_record is None:
            kyc_record = KYC(
                user_id=user_id
            )
            db.add(kyc_record)

        kyc_record.document_type = submission.document_type.value
        kyc_record.provider = "bytid"
        kyc_record.provider_reference = provider_result["request_id"]
        kyc_record.status = KYCStatus.IN_PROGRESS.value
        kyc_record.submitted_at = datetime.now(timezone.utc)
        kyc_record.reviewed_at = None

        db.commit()
        db.refresh(kyc_record)

        return kyc_record, provider_result["verification_url"]

    except BytidAPIError:
        db.rollback()
        raise

    except Exception:
        db.rollback()
        raise

