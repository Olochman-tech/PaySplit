"""Transactional enqueueing and retryable delivery for email notifications."""
import logging
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, or_, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, sessionmaker

from app.models.notification_outbox import NotificationOutbox
from app.services import email_service


logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 5
BASE_RETRY_DELAY = timedelta(seconds=60)
MAX_RETRY_DELAY = timedelta(minutes=15)
CLAIM_LEASE = timedelta(minutes=2)
CLAIM_RENEW_INTERVAL = timedelta(seconds=30)
DEFAULT_BATCH_SIZE = 100


@dataclass(frozen=True)
class _ClaimedNotification:
    id: uuid.UUID
    claim_token: uuid.UUID
    recipient_email: str
    subject: str
    message: str


def enqueue_notification(
    db: Session,
    *,
    user_id: uuid.UUID | None,
    recipient_email: str,
    notification_type: str,
    idempotency_key: str,
    subject: str,
    message: str,
) -> bool:
    """Insert into the caller's transaction; return False for a duplicate key."""
    values = {
        "id": uuid.uuid4(),
        "user_id": user_id,
        "recipient_email": recipient_email,
        "notification_type": notification_type,
        "idempotency_key": idempotency_key,
        "subject": subject,
        "message": message,
        "status": "pending",
        "attempt_count": 0,
        "max_attempts": MAX_ATTEMPTS,
    }
    statement = _enqueue_statement(db.get_bind().dialect.name, values)
    result = db.execute(statement)
    return result.rowcount == 1


def _enqueue_statement(dialect_name: str, values: dict[str, object]):
    if dialect_name == "postgresql":
        statement = postgresql_insert(NotificationOutbox).values(**values)
    elif dialect_name == "sqlite":
        statement = sqlite_insert(NotificationOutbox).values(**values)
    else:
        raise RuntimeError(
            f"Notification outbox enqueue does not support database dialect {dialect_name!r}."
        )
    return statement.on_conflict_do_nothing(
        index_elements=[NotificationOutbox.idempotency_key]
    )


def _claim_statement(now: datetime, batch_size: int):
    due_pending = and_(
        NotificationOutbox.status == "pending",
        NotificationOutbox.next_attempt_at <= now,
    )
    abandoned_sending = and_(
        NotificationOutbox.status == "sending",
        NotificationOutbox.claim_expires_at <= now,
    )
    return (
        select(NotificationOutbox)
        .where(or_(due_pending, abandoned_sending))
        .order_by(NotificationOutbox.next_attempt_at, NotificationOutbox.created_at)
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    )


def _clear_claim(notification: NotificationOutbox) -> None:
    notification.claim_token = None
    notification.claimed_at = None
    notification.claim_expires_at = None


def _claim_batch(
    session_factory: sessionmaker,
    *,
    due_before: datetime,
    batch_size: int,
) -> tuple[list[_ClaimedNotification], int]:
    claimed: list[_ClaimedNotification] = []
    exhausted = 0
    with session_factory() as session:
        with session.begin():
            rows = session.scalars(_claim_statement(due_before, batch_size)).all()
            claimed_at = datetime.now(timezone.utc)
            for notification in rows:
                if notification.attempt_count >= notification.max_attempts:
                    notification.status = "failed"
                    notification.last_error_category = "attempts_exhausted"
                    _clear_claim(notification)
                    exhausted += 1
                    continue

                token = uuid.uuid4()
                notification.status = "sending"
                notification.attempt_count += 1
                notification.last_attempt_at = claimed_at
                notification.claim_token = token
                notification.claimed_at = claimed_at
                notification.claim_expires_at = claimed_at + CLAIM_LEASE
                claimed.append(
                    _ClaimedNotification(
                        id=notification.id,
                        claim_token=token,
                        recipient_email=notification.recipient_email,
                        subject=notification.subject,
                        message=notification.message,
                    )
                )
    return claimed, exhausted


def _get_claimed_row(
    session: Session,
    notification: _ClaimedNotification,
) -> NotificationOutbox | None:
    return session.scalar(
        select(NotificationOutbox)
        .where(
            NotificationOutbox.id == notification.id,
            NotificationOutbox.status == "sending",
            NotificationOutbox.claim_token == notification.claim_token,
        )
        .with_for_update()
    )


def _renew_claim(
    session_factory: sessionmaker,
    notification: _ClaimedNotification,
) -> bool:
    now = datetime.now(timezone.utc)
    with session_factory() as session:
        with session.begin():
            row = _get_claimed_row(session, notification)
            if row is None:
                return False
            row.claim_expires_at = now + CLAIM_LEASE
    return True


def _renew_claim_while_sending(
    stop_event: threading.Event,
    session_factory: sessionmaker,
    notification: _ClaimedNotification,
) -> None:
    while not stop_event.wait(CLAIM_RENEW_INTERVAL.total_seconds()):
        try:
            if not _renew_claim(session_factory, notification):
                return
        except Exception as error:
            logger.warning(
                "Notification claim renewal deferred (notification_id=%s, error_type=%s).",
                notification.id,
                type(error).__name__,
            )


def _send_with_lease_renewal(
    session_factory: sessionmaker,
    notification: _ClaimedNotification,
) -> bool:
    if not _renew_claim(session_factory, notification):
        return False

    stop_event = threading.Event()
    renewal_thread = threading.Thread(
        target=_renew_claim_while_sending,
        args=(stop_event, session_factory, notification),
        daemon=True,
    )
    renewal_thread.start()
    try:
        email_service.send_email(
            notification.recipient_email,
            notification.subject,
            notification.message,
        )
    finally:
        stop_event.set()
        renewal_thread.join()
    return True


def _mark_sent(
    session_factory: sessionmaker,
    notification: _ClaimedNotification,
    *,
    sent_at: datetime,
) -> bool:
    with session_factory() as session:
        with session.begin():
            row = _get_claimed_row(session, notification)
            if row is None:
                return False
            row.status = "sent"
            row.sent_at = sent_at
            row.last_error_category = None
            _clear_claim(row)
    return True


def _retry_delay(attempt_count: int) -> timedelta:
    if attempt_count < 1:
        raise ValueError("Attempt count must be positive.")
    delay = BASE_RETRY_DELAY
    for _ in range(1, attempt_count):
        delay = min(delay * 2, MAX_RETRY_DELAY)
        if delay == MAX_RETRY_DELAY:
            break
    return delay


def _safe_error_category(error: Exception) -> str:
    if isinstance(error, email_service.EmailDeliveryUnavailable):
        return "email_delivery_unavailable"
    return "unexpected_delivery_error"


def _mark_failed_attempt(
    session_factory: sessionmaker,
    notification: _ClaimedNotification,
    *,
    failed_at: datetime,
    error_category: str,
) -> str | None:
    with session_factory() as session:
        with session.begin():
            row = _get_claimed_row(session, notification)
            if row is None:
                return None

            row.last_error_category = error_category
            if row.attempt_count >= row.max_attempts:
                row.status = "failed"
                _clear_claim(row)
                return "failed"

            row.status = "pending"
            row.next_attempt_at = failed_at + _retry_delay(row.attempt_count)
            _clear_claim(row)
            return "retrying"


def deliver_pending_notifications(
    db: Session,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    now: datetime | None = None,
) -> dict[str, int]:
    """Deliver due messages without holding a claim transaction during SMTP."""
    if batch_size < 1:
        raise ValueError("Batch size must be positive.")
    due_before = now or datetime.now(timezone.utc)
    if due_before.tzinfo is None or due_before.utcoffset() is None:
        raise ValueError("Delivery time must be timezone-aware.")

    session_factory = sessionmaker(
        bind=db.get_bind(),
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    result = {
        "sent": 0,
        "retrying": 0,
        "failed": 0,
        "stale_claims": 0,
    }

    while True:
        claimed, exhausted = _claim_batch(
            session_factory,
            due_before=due_before,
            batch_size=1,
        )
        result["failed"] += exhausted
        if not claimed:
            break

        for notification in claimed:
            try:
                still_owned = _send_with_lease_renewal(
                    session_factory,
                    notification,
                )
            except Exception as error:
                category = _safe_error_category(error)
                outcome = _mark_failed_attempt(
                    session_factory,
                    notification,
                    failed_at=datetime.now(timezone.utc),
                    error_category=category,
                )
                if outcome is None:
                    result["stale_claims"] += 1
                    continue
                result[outcome] += 1
                logger.warning(
                    "Notification delivery did not complete (notification_id=%s, category=%s).",
                    notification.id,
                    category,
                )
                continue

            if not still_owned:
                result["stale_claims"] += 1
                continue

            if _mark_sent(
                session_factory,
                notification,
                sent_at=datetime.now(timezone.utc),
            ):
                result["sent"] += 1
            else:
                result["stale_claims"] += 1

    return result
