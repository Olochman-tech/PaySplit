import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Uuid,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class BeneficiaryTransfer(Base):
    """Durable Paystack payout attempt linked to one salary allocation."""

    __tablename__ = "beneficiary_transfers"
    __table_args__ = (
        UniqueConstraint("allocation_id", name="uq_beneficiary_transfer_allocation"),
        UniqueConstraint("reference", name="uq_beneficiary_transfer_reference"),
        UniqueConstraint("provider_transfer_id", name="uq_beneficiary_transfer_provider_id"),
        CheckConstraint("amount_kobo > 0", name="ck_beneficiary_transfer_amount_positive"),
        CheckConstraint(
            "status IN ('pending', 'processing', 'success', 'failed', 'uncertain', 'reversed')",
            name="ck_beneficiary_transfer_status",
        ),
        Index("ix_beneficiary_transfers_receipt_id", "salary_receipt_id"),
        Index("ix_beneficiary_transfers_user_id", "user_id"),
        Index("ix_beneficiary_transfers_status", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    allocation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("salary_allocations.id", ondelete="RESTRICT"), nullable=False
    )
    salary_receipt_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("salary_receipts.id", ondelete="RESTRICT"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    beneficiary_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("beneficiaries.id", ondelete="RESTRICT"), nullable=False
    )
    reference: Mapped[str] = mapped_column(String(100), nullable=False)
    amount_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="NGN")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    provider_transfer_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    provider_transfer_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    initiated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
