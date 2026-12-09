import uuid

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class BeneficiaryCategory(str, Enum):
    FAMILY = "Family"
    PERSONAL = "Personal"
    RENT = "Rent"
    UTILITIES = "Utilities"
    EDUCATION = "Education"
    BILLS = "Bills"
    OTHER = "Other"


class BeneficiaryCreate(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    category: BeneficiaryCategory
    bank_name: str = Field(min_length=2, max_length=100)
    bank_code: str = Field(min_length=1, max_length=20)
    account_number: str = Field(pattern=r"^\d{10}$")
    narration: str | None = Field(default=None, max_length=255)


class BeneficiaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    category: BeneficiaryCategory
    bank_name: str
    account_name: str
    account_number_last4: str
    narration: str | None
    created_at: datetime
