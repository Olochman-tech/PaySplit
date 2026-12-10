from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
import uuid
from datetime import datetime
from fastapi import Query
from app.schemas.history import Page, WalletBalanceResponse, WalletTransactionItem
from app.services.wallet_service import get_wallet_balance, get_wallet_transactions

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.user import User
from app.schemas.wallet import WalletCreate, WalletResponse
from app.services.wallet_service import create_wallet, get_user_wallets


import csv
import io
from fastapi import Response
from app.services.wallet_service import export_wallet_transactions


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


@router.get("/{wallet_id}/balance", response_model=WalletBalanceResponse)
def wallet_balance(
    wallet_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    result = get_wallet_balance(db, current_user.id, wallet_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Wallet not found.")
    return result


@router.get("/{wallet_id}/transactions", response_model=Page[WalletTransactionItem])
def wallet_transactions(
    wallet_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    transaction_type: str | None = Query(default=None, min_length=1, max_length=50),
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if start_at and end_at and start_at > end_at:
        raise HTTPException(status_code=422, detail="start_at must be before or equal to end_at.")
    result = get_wallet_transactions(
        db, current_user.id, wallet_id, limit=limit, offset=offset,
        transaction_type=transaction_type, start_at=start_at, end_at=end_at,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Wallet not found.")
    items, total = result
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get(
    "/{wallet_id}/statement.csv",
    response_class=Response,
    responses={200: {"content": {"text/csv": {"schema": {"type": "string", "format": "binary"}}}}},
)
def wallet_statement_csv(
    wallet_id: uuid.UUID,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if start_at and end_at and start_at > end_at:
        raise HTTPException(status_code=422, detail="start_at must be before or equal to end_at.")
    try:
        rows = export_wallet_transactions(
            db, current_user.id, wallet_id, start_at=start_at, end_at=end_at,
        )
    except OverflowError as error:
        raise HTTPException(status_code=413, detail=str(error)) from error
    if rows is None:
        raise HTTPException(status_code=404, detail="Wallet not found.")

    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow((
        "transaction_id", "reference", "transaction_type", "status",
        "direction", "amount_kobo", "currency", "created_at",
    ))
    for row in rows:
        writer.writerow((
            str(row["transaction_id"]),
            _spreadsheet_safe(row["reference"]),
            _spreadsheet_safe(row["transaction_type"]),
            _spreadsheet_safe(row["status"]),
            _spreadsheet_safe(row["direction"]),
            row["amount_kobo"],
            _spreadsheet_safe(row["currency"]),
            row["created_at"].isoformat(),
        ))
    filename = f"wallet-{wallet_id}-statement.csv"
    return Response(
        content=output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _spreadsheet_safe(value: str) -> str:
    value = str(value)
    if value.startswith(("=", "+", "-", "@", "\t", "\r")) or value.lstrip(
        " \t\r\n"
    ).startswith(("=", "+", "-", "@")):
        return "'" + value
    return value
