import uuid

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class WalletCategory(str, Enum):
    SAVINGS = "Savings"
    EMERGENCY = "Emergency"
    RENT = "Rent"
    BILLS = "Bills"
    EDUCATION = "Education"
    TRAVEL = "Travel"
    INVESTMENT = "Investment"
    OTHER = "Other"


class WalletCreate(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    category: WalletCategory
    description: str | None = Field(default=None, max_length=255)
    target_kobo: int | None = Field(default=None, gt=0)


class WalletResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    category: WalletCategory
    description: str | None
    target_kobo: int | None
    created_at: datetime
