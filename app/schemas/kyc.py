
import uuid

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict


class KYCDocumentType(str, Enum):
    BVN = "BVN"
    NIN = "NIN"


class KYCStatus(str, Enum):
    NOT_STARTED = "not_started"
    IN_PROGRESS = "in_progress"
    PENDING_REVIEW = "pending_review"
    ACTION_REQUIRED = "action_required"
    APPROVED = "approved"
    REJECTED = "rejected"
    REVERIFICATION_REQUIRED = "reverification_required"


class KYCSubmission(BaseModel):
    document_type: KYCDocumentType


class KYCResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    document_type: KYCDocumentType | None
    status: KYCStatus
    provider: str | None
    submitted_at: datetime | None
    reviewed_at: datetime | None
    created_at: datetime
    updated_at: datetime

class KYCStartResponse(BaseModel):
    kyc: KYCResponse
    verification_url: str
