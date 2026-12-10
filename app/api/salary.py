import secrets

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.kyc import KYC
from app.models.salary_receipt import SalaryReceipt
from app.models.user import User
from app.providers.paystack import PaystackAPIError, initialize_transaction
from app.schemas.salary import SalaryPaymentCreate, SalaryPaymentResponse

router = APIRouter(prefix="/api/v1/salary", tags=["Salary"])


@router.post(
    "/payments",
    response_model=SalaryPaymentResponse,
    status_code=status.HTTP_201_CREATED
)
def create_salary_payment(
    payment: SalaryPaymentCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    if current_user.role != "user":
        raise HTTPException(
            status_code=403,
            detail="Only regular user accounts can initiate salary payments."
        )

    kyc = db.query(KYC).filter(
        KYC.user_id == current_user.id
    ).first()

    if not kyc or kyc.status != "approved":
        raise HTTPException(
            status_code=403,
            detail="Approved KYC is required before initiating salary payments."
        )

    amount_kobo = payment.amount_naira * 100
    reference = f"PAY-{secrets.token_urlsafe(24)}"

    receipt = SalaryReceipt(
        user_id=current_user.id,
        provider="paystack",
        provider_reference=reference,
        amount_kobo=amount_kobo,
        currency="NGN",
        status="pending"
    )

    db.add(receipt)
    db.commit()
    db.refresh(receipt)

    try:
        checkout = initialize_transaction(
            email=current_user.email,
            amount_kobo=amount_kobo,
            reference=reference,
            metadata={
                "type": "salary",
                "user_id": str(current_user.id)
            }
        )
    except PaystackAPIError as error:
        receipt.status = "initialization_failed"
        db.commit()
        raise HTTPException(
            status_code=502,
            detail=str(error)
        )

    return SalaryPaymentResponse(
        reference=checkout["reference"],
        authorization_url=checkout["authorization_url"],
        status="pending"
    )
