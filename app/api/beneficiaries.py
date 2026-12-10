from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from typing import Literal
import uuid
from fastapi import Query
from app.schemas.history import BeneficiaryTransferItem, Page
from app.services.beneficiary_service import get_user_beneficiary_transfers

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.user import User
from app.schemas.beneficiary import (
    BeneficiaryCreate,
    BeneficiaryResponse
)
from app.services.beneficiary_service import (
    create_beneficiary,
    get_user_beneficiaries
)
from app.providers.paystack import PaystackAPIError


router = APIRouter(
    prefix="/api/v1/beneficiaries",
    tags=["Beneficiaries"]
)


@router.post(
    "",
    response_model=BeneficiaryResponse,
    status_code=status.HTTP_201_CREATED
)
def create_user_beneficiary(
    beneficiary_data: BeneficiaryCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    if current_user.role != "user":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only customers can create beneficiaries."
        )

    try:
        return create_beneficiary(
            db,
            current_user.id,
            beneficiary_data
        )
    except PaystackAPIError as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(error)
        ) from error


@router.get(
    "",
    response_model=list[BeneficiaryResponse]
)
def list_user_beneficiaries(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    return get_user_beneficiaries(db, current_user.id)


@router.get("/{beneficiary_id}/transfers", response_model=Page[BeneficiaryTransferItem])
def beneficiary_transfers(
    beneficiary_id: uuid.UUID,
    status_filter: Literal["pending", "processing", "success", "failed", "uncertain", "reversed"] | None = Query(
        default=None, alias="status"
    ),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    result = get_user_beneficiary_transfers(
        db, current_user.id, beneficiary_id,
        status=status_filter, limit=limit, offset=offset,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Beneficiary not found.")
    items, total = result
    return {"items": items, "total": total, "limit": limit, "offset": offset}
