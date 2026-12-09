from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.beneficiary import Beneficiary
from app.schemas.beneficiary import BeneficiaryCreate
from app.providers.paystack import (
    resolve_bank_account,
    create_transfer_recipient
)


def create_beneficiary(
    db: Session,
    user_id,
    beneficiary_data: BeneficiaryCreate
) -> Beneficiary:
    resolved = resolve_bank_account(
        beneficiary_data.account_number,
        beneficiary_data.bank_code
    )

    recipient = create_transfer_recipient(
        resolved["account_name"],
        beneficiary_data.account_number,
        beneficiary_data.bank_code
    )

    beneficiary = Beneficiary(
        user_id=user_id,
        name=beneficiary_data.name.strip(),
        category=beneficiary_data.category.value,
        bank_name=beneficiary_data.bank_name.strip(),
        bank_code=beneficiary_data.bank_code,
        account_name=recipient["account_name"],
        account_number_last4=recipient["account_number_last4"],
        recipient_code=recipient["recipient_code"],
        narration=beneficiary_data.narration
    )

    db.add(beneficiary)
    db.commit()
    db.refresh(beneficiary)

    return beneficiary


def get_user_beneficiaries(
    db: Session,
    user_id
) -> list[Beneficiary]:
    return list(
        db.scalars(
            select(Beneficiary)
            .where(Beneficiary.user_id == user_id)
            .order_by(Beneficiary.created_at.desc())
        ).all()
    )
