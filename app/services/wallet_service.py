from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.wallet import Wallet
from app.schemas.wallet import WalletCreate


def create_wallet(
    db: Session,
    user_id,
    wallet_data: WalletCreate
) -> Wallet:

    wallet = Wallet(
        user_id=user_id,
        name=wallet_data.name.strip(),
        category=wallet_data.category.value,
        description=wallet_data.description,
        target_kobo=wallet_data.target_kobo
    )

    db.add(wallet)
    db.commit()
    db.refresh(wallet)

    return wallet


def get_user_wallets(
    db: Session,
    user_id
) -> list[Wallet]:

    return list(
        db.scalars(
            select(Wallet)
            .where(Wallet.user_id == user_id)
            .order_by(Wallet.created_at.desc())
        ).all()
    )
