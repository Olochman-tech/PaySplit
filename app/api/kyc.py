 
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.user import User
from app.schemas.kyc import (
    KYCSubmission,
    KYCResponse,
    KYCStartResponse
)
from app.services.kyc_service import (
    get_kyc_record,
    start_kyc_verification
)
from app.services.bytid_service import BytidAPIError


router = APIRouter(
    prefix="/api/v1/kyc",
    tags=["KYC Verification"]
)


@router.get(
    "/me",
    response_model=KYCResponse
)
def get_my_kyc(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    kyc_record = get_kyc_record(
        db,
        current_user.id
    )

    if kyc_record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="KYC record not found. Please start verification."
        )

    return kyc_record


@router.post(
    "/submit",
    response_model=KYCStartResponse,
    status_code=status.HTTP_201_CREATED
)
def submit_kyc(
    submission: KYCSubmission,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    try:
        kyc_record, verification_url = start_kyc_verification(
            db,
            current_user.id,
            submission
        )

        return {
            "kyc": kyc_record,
            "verification_url": verification_url
        }

    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(error)
        )

    except BytidAPIError as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(error)
        )

    except Exception as error:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to start KYC verification."
        ) from error

