import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Uuid,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class SalaryAllocationExecution(Base):
    __tablename__ = "salary_allocation_executions"

    __table_args__ = (
        UniqueConstraint("salary_receipt_id", name="uq_allocation_execution_receipt"),
        ForeignKeyConstraint(
            ["salary_receipt_id", "user_id"],
            ["salary_receipts.id", "salary_receipts.user_id"],
            name="fk_salary_execution_receipt_user",
            ondelete="RESTRICT",
        ),
        CheckConstraint("salary_kobo >= 0", name="ck_salary_execution_salary_nonnegative"),
        CheckConstraint("total_allocated_kobo >= 0", name="ck_salary_execution_allocated_nonnegative"),
        CheckConstraint("remaining_kobo >= 0", name="ck_salary_execution_remaining_nonnegative"),
        CheckConstraint(
            "total_allocated_kobo + remaining_kobo = salary_kobo",
            name="ck_salary_execution_balanced_allocation",
        ),
        CheckConstraint("status IN ('ready')", name="ck_salary_execution_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    salary_receipt_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("salary_receipts.id", ondelete="RESTRICT"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    salary_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_allocated_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    remaining_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="ready")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class SalaryAllocation(Base):
    __tablename__ = "salary_allocations"

    __table_args__ = (
        UniqueConstraint("execution_id", "split_rule_id", name="uq_salary_allocation_rule"),
        CheckConstraint("requested_kobo >= 0", name="ck_salary_allocation_requested_nonnegative"),
        CheckConstraint("available_kobo >= 0", name="ck_salary_allocation_available_nonnegative"),
        CheckConstraint("allocated_kobo >= 0", name="ck_salary_allocation_allocated_nonnegative"),
        CheckConstraint("allocated_kobo <= requested_kobo", name="ck_salary_allocation_not_over_requested"),
        CheckConstraint("allocated_kobo <= available_kobo", name="ck_salary_allocation_not_over_available"),
        CheckConstraint(
            "destination_type IN ('wallet', 'beneficiary')",
            name="ck_salary_allocation_destination_type",
        ),
        CheckConstraint(
            "allocation_type IN ('fixed', 'percentage')",
            name="ck_salary_allocation_type",
        ),
        CheckConstraint("status IN ('allocated', 'skipped')", name="ck_salary_allocation_status"),
        CheckConstraint(
            "status != 'skipped' OR allocated_kobo = 0",
            name="ck_salary_allocation_skipped_is_zero",
        ),
        CheckConstraint(
            "status != 'allocated' OR allocated_kobo = requested_kobo",
            name="ck_salary_allocation_allocated_matches_request",
        ),
        CheckConstraint(
            "fulfillment_status IN ('skipped', 'pending', 'processing', 'success', 'failed', 'uncertain', 'reversed')",
            name="ck_salary_allocation_fulfillment_status",
        ),
        CheckConstraint(
            "(status = 'skipped' AND fulfillment_status = 'skipped') OR "
            "(status = 'allocated' AND fulfillment_status != 'skipped')",
            name="ck_salary_allocation_fulfillment_matches_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    execution_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("salary_allocation_executions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    split_rule_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("split_rules.id", ondelete="RESTRICT"), nullable=False
    )
    destination_type: Mapped[str] = mapped_column(String(20), nullable=False)
    destination_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    allocation_type: Mapped[str] = mapped_column(String(20), nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False)
    requested_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    available_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    allocated_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    fulfillment_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
