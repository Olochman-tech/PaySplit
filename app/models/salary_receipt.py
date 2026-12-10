import uuid

from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Integer,
    String,
    Uuid,
    UniqueConstraint,
    func
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class SalaryReceipt(Base):
    __tablename__ = "salary_receipts"

    __table_args__ = (
        UniqueConstraint(
            "provider",
            "provider_reference",
            name="uq_salary_provider_reference"
        ),
        UniqueConstraint(
            "provider",
            "provider_transaction_id",
            name="uq_salary_provider_transaction"
        ),
        UniqueConstraint("id", "user_id", name="uq_salary_receipt_id_user"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True
    )

    provider: Mapped[str] = mapped_column(
        String(50),
        nullable=False
    )

    provider_reference: Mapped[str] = mapped_column(
        String(255),
        nullable=False
    )

    provider_transaction_id: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True
    )

    provider_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    amount_kobo: Mapped[int] = mapped_column(
        Integer,
        nullable=False
    )

    currency: Mapped[str] = mapped_column(
        String(3),
        default="NGN",
        nullable=False
    )

    status: Mapped[str] = mapped_column(
        String(30),
        default="pending",
        nullable=False
    )

    received_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False
    )
