from datetime import datetime
from enum import Enum
from uuid import UUID

from pydantic import BaseModel, Field, model_validator


class DestinationType(str, Enum):
    WALLET = "wallet"
    BENEFICIARY = "beneficiary"


class AllocationType(str, Enum):
    FIXED = "fixed"
    PERCENTAGE = "percentage"


class SplitRuleStatus(str, Enum):
    DRAFT = "draft"
    ACTIVE = "active"
    PAUSED = "paused"
    DELETED = "deleted"


class SplitRuleCreate(BaseModel):
    destination_type: DestinationType
    destination_id: UUID
    allocation_type: AllocationType
    value: int = Field(gt=0)
    priority: int = Field(default=5, ge=1, le=10)

    @model_validator(mode="after")
    def validate_allocation_value(self):
        if self.allocation_type == AllocationType.PERCENTAGE and self.value > 100:
            raise ValueError("Percentage value cannot exceed 100")
        return self


class SplitRuleUpdate(BaseModel):
    allocation_type: AllocationType | None = None
    value: int | None = Field(default=None, gt=0)
    priority: int | None = Field(default=None, ge=1, le=10)

    @model_validator(mode="after")
    def validate_update(self):
        if self.value is not None and self.allocation_type == AllocationType.PERCENTAGE:
            if self.value > 100:
                raise ValueError("Percentage value cannot exceed 100")
        return self


class SplitRuleStatusUpdate(BaseModel):
    status: SplitRuleStatus


class SplitRuleResponse(BaseModel):
    id: UUID
    destination_type: str
    destination_id: UUID
    allocation_type: str
    value: int
    priority: int
    status: str
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class AllocationPreviewRequest(BaseModel):
    salary_kobo: int = Field(gt=0, le=1_000_000_000)


class AllocationPreviewItem(BaseModel):
    rule_id: UUID
    destination_type: DestinationType
    destination_id: UUID
    allocation_type: AllocationType
    requested_kobo: int = Field(ge=0)
    available_kobo: int = Field(ge=0)
    allocated_kobo: int = Field(ge=0)
    status: str


class AllocationPreviewResponse(BaseModel):
    salary_kobo: int
    total_allocated_kobo: int
    remaining_kobo: int
    allocations: list[AllocationPreviewItem]
