import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class NotificationOutbox(Base):
    """Durable email notification awaiting delivery or retry."""

    __tablename__ = "notification_outbox"
    __table_args__ = (
        CheckConstraint(
            "notification_type IN ("
            "'salary_received', 'salary_allocation_completed', "
            "'wallet_allocation_completed', 'beneficiary_transfer_succeeded', "
            "'beneficiary_transfer_failed', 'beneficiary_transfer_processing', "
            "'beneficiary_transfer_uncertain')",
            name="ck_notification_outbox_type",
        ),
        CheckConstraint(
            "status IN ('pending', 'sending', 'sent', 'failed')",
            name="ck_notification_outbox_status",
        ),
        CheckConstraint(
            "attempt_count >= 0 AND max_attempts > 0 AND attempt_count <= max_attempts",
            name="ck_notification_outbox_attempts",
        ),
        CheckConstraint(
            "status != 'failed' OR attempt_count = max_attempts",
            name="ck_notification_outbox_failed_exhausted",
        ),
        CheckConstraint(
            "(status = 'sending' AND claim_token IS NOT NULL "
            "AND claimed_at IS NOT NULL AND claim_expires_at IS NOT NULL) "
            "OR (status != 'sending' AND claim_token IS NULL "
            "AND claimed_at IS NULL AND claim_expires_at IS NULL)",
            name="ck_notification_outbox_claim_state",
        ),
        UniqueConstraint(
            "idempotency_key",
            name="uq_notification_outbox_idempotency_key",
        ),
        Index(
            "ix_notification_outbox_status_next_attempt",
            "status",
            "next_attempt_at",
        ),
        Index(
            "ix_notification_outbox_status_claim_expiry",
            "status",
            "claim_expires_at",
        ),
        Index(
            "ix_notification_outbox_user_created",
            "user_id",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    recipient_email: Mapped[str] = mapped_column(String(320), nullable=False)
    notification_type: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="pending"
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default="5"
    )
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    claim_token: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    claimed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    claim_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error_category: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
