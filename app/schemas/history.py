import uuid
from datetime import datetime
from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict


T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int


class WalletBalanceResponse(BaseModel):
    wallet_id: uuid.UUID
    balance_kobo: int
    target_kobo: int | None
    remaining_to_target_kobo: int | None
    currency: str = "NGN"


class WalletTransactionItem(BaseModel):
    transaction_id: uuid.UUID
    reference: str
    transaction_type: str
    status: str
    direction: str
    amount_kobo: int
    currency: str
    created_at: datetime


class BeneficiaryTransferItem(BaseModel):
    id: uuid.UUID
    beneficiary_id: uuid.UUID
    reference: str
    amount_kobo: int
    currency: str
    status: str
    created_at: datetime
    initiated_at: datetime | None
    completed_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class AdminTransferItem(BeneficiaryTransferItem):
    user_id: uuid.UUID
    salary_receipt_id: uuid.UUID


class SalaryReceiptItem(BaseModel):
    id: uuid.UUID
    provider_reference: str
    amount_kobo: int
    currency: str
    status: str
    received_at: datetime | None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class SalaryAllocationItem(BaseModel):
    id: uuid.UUID
    split_rule_id: uuid.UUID
    destination_type: str
    destination_id: uuid.UUID
    destination_label: str
    destination_account_last4: str | None = None
    allocation_type: str
    priority: int
    requested_kobo: int
    allocated_kobo: int
    status: str
    fulfillment_status: str

    model_config = ConfigDict(from_attributes=True)


class SalaryReceiptDetail(SalaryReceiptItem):
    allocations: list[SalaryAllocationItem]
