from typing import Literal
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.beneficiary_transfer import BeneficiaryTransfer
from app.models.salary_receipt import SalaryReceipt
from app.models.user import User
from app.schemas.history import AdminTransferItem, Page, SalaryReceiptItem
from app.schemas.user import UserResponse
from app.services.history_service import list_salary_receipts


router = APIRouter(prefix="/api/v1/admin", tags=["Administration"])


def require_admin(user: User) -> None:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator access is required.")


@router.get("/users", response_model=Page[UserResponse])
def list_users(
    search: str | None = Query(default=None, min_length=1, max_length=255),
    role: Literal["user", "admin"] | None = None,
    email_verified: bool | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_admin(current_user)
    statement = select(User)
    if search:
        pattern = f"%{search.strip()}%"
        statement = statement.where(
            User.email.ilike(pattern)
            | User.first_name.ilike(pattern)
            | User.last_name.ilike(pattern)
        )
    if role:
        statement = statement.where(User.role == role)
    if email_verified is not None:
        statement = statement.where(User.is_email_verified == email_verified)
    total = int(db.scalar(select(func.count()).select_from(statement.subquery())) or 0)
    items = db.scalars(
        statement.order_by(User.created_at.desc(), User.id.desc()).limit(limit).offset(offset)
    ).all()
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/salary-receipts", response_model=Page[SalaryReceiptItem])
def list_all_salary_receipts(
    status_filter: Literal["pending", "received", "initialization_failed", "failed"] | None = Query(
        default=None, alias="status"
    ),
    user_id: uuid.UUID | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_admin(current_user)
    items, total = list_salary_receipts(
        db, user_id=user_id, status=status_filter, limit=limit, offset=offset,
    )
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/transfers", response_model=Page[AdminTransferItem])
def list_transfers(
    status_filter: Literal["pending", "processing", "success", "failed", "uncertain", "reversed"] | None = Query(
        default=None, alias="status"
    ),
    user_id: uuid.UUID | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_admin(current_user)
    statement = select(BeneficiaryTransfer)
    if status_filter:
        statement = statement.where(BeneficiaryTransfer.status == status_filter)
    if user_id:
        statement = statement.where(BeneficiaryTransfer.user_id == user_id)
    total = int(db.scalar(select(func.count()).select_from(statement.subquery())) or 0)
    items = db.scalars(
        statement.order_by(BeneficiaryTransfer.created_at.desc(), BeneficiaryTransfer.id.desc())
        .limit(limit).offset(offset)
    ).all()
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/summary")
def admin_summary(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_admin(current_user)
    return {
        "users": int(db.scalar(select(func.count(User.id))) or 0),
        "unverified_users": int(db.scalar(
            select(func.count(User.id)).where(User.is_email_verified.is_(False))
        ) or 0),
        "pending_salary_receipts": int(db.scalar(
            select(func.count(SalaryReceipt.id)).where(SalaryReceipt.status == "pending")
        ) or 0),
        "uncertain_transfers": int(db.scalar(
            select(func.count(BeneficiaryTransfer.id)).where(BeneficiaryTransfer.status == "uncertain")
        ) or 0),
    }
