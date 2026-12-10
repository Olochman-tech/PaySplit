from pydantic import BaseModel, Field


class SalaryPaymentCreate(BaseModel):
    amount_naira: int = Field(ge=100, le=10_000_000)


class SalaryPaymentResponse(BaseModel):
    reference: str
    authorization_url: str
    status: str
