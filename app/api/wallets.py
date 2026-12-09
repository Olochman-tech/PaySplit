from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.user import User
from app.schemas.wallet import WalletCreate, WalletResponse
from app.services.wallet_service import create_wallet, get_user_wallets


router = APIRouter(
    prefix="/api/v1/wallets",
    tags=["Wallets"]
)


@router.post(
    "",
    response_model=WalletResponse,
    status_code=status.HTTP_201_CREATED
)
def create_user_wallet(
    wallet_data: WalletCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    if current_user.role != "user":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only customers can create wallets."
        )

    return create_wallet(db, current_user.id, wallet_data)


@router.get("", response_model=list[WalletResponse])
def list_user_wallets(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    return get_user_wallets(db, current_user.id)
