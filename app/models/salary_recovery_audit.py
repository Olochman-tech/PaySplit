import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class SalaryReceiptRecoveryAudit(Base):
    __tablename__ = "salary_receipt_recovery_audits"

    __table_args__ = (
        CheckConstraint(
            "status IN ('started', 'succeeded', 'failed', 'duplicate')",
            name="ck_salary_recovery_audit_status",
        ),
        CheckConstraint(
            "status != 'failed' OR failure_code IS NOT NULL",
            name="ck_salary_recovery_failed_has_code",
        ),
        CheckConstraint(
            "status = 'started' OR completed_at IS NOT NULL",
            name="ck_salary_recovery_completed_has_timestamp",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    salary_receipt_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("salary_receipts.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    admin_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="started"
    )
    failure_code: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
