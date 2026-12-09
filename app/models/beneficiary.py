import uuid

from datetime import datetime
from sqlalchemy import DateTime, ForeignKey, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class Beneficiary(Base):
    __tablename__ = "beneficiaries"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False
    )

    name: Mapped[str] = mapped_column(
        String(100),
        nullable=False
    )

    category: Mapped[str] = mapped_column(
        String(30),
        nullable=False
    )

    bank_name: Mapped[str] = mapped_column(
        String(100),
        nullable=False
    )

    bank_code: Mapped[str] = mapped_column(
        String(20),
        nullable=False
    )

    account_name: Mapped[str] = mapped_column(
        String(150),
        nullable=False
    )

    account_number_last4: Mapped[str] = mapped_column(
        String(4),
        nullable=False
    )

    recipient_code: Mapped[str] = mapped_column(
        String(100),
        unique=True,
        nullable=False
    )

    narration: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False
    )
