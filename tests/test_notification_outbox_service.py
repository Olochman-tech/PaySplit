import uuid
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.notification_outbox import NotificationOutbox
from app.models.user import User
from app.services.email_service import EmailDeliveryUnavailable
from app.services.notification_outbox_service import (
    BASE_RETRY_DELAY,
    CLAIM_LEASE,
    MAX_ATTEMPTS,
    MAX_RETRY_DELAY,
    _ClaimedNotification,
    _claim_batch,
    _claim_statement,
    _enqueue_statement,
    _renew_claim,
    _retry_delay,
    deliver_pending_notifications,
    enqueue_notification,
)


@pytest.fixture
def notification_sessions():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    yield session_factory
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def _new_user(db) -> User:
    user = User(
        first_name="Outbox",
        last_name="Tester",
        email=f"outbox-{uuid.uuid4().hex}@example.com",
        password_hash="test-password-hash",
    )
    db.add(user)
    db.flush()
    return user


def _enqueue(db, user: User, idempotency_key: str) -> bool:
    return enqueue_notification(
        db,
        user_id=user.id,
        recipient_email=user.email,
        notification_type="salary_received",
        idempotency_key=idempotency_key,
        subject="Salary received",
        message="Your salary payment was received.",
    )


def _get_notification(session_factory, notification_id):
    with session_factory() as db:
        return db.get(NotificationOutbox, notification_id)


def test_duplicate_enqueue_is_safe_inside_callers_transaction(notification_sessions):
    with notification_sessions() as db:
        user = _new_user(db)
        assert _enqueue(db, user, "salary-received:receipt-1") is True
        assert _enqueue(db, user, "salary-received:receipt-1") is False
        assert db.in_transaction()
        second_user = _new_user(db)
        db.commit()
        assert second_user.id is not None

        rows = db.scalars(
            select(NotificationOutbox).where(
                NotificationOutbox.idempotency_key == "salary-received:receipt-1"
            )
        ).all()
        assert len(rows) == 1


def test_postgresql_claim_query_uses_skip_locked():
    statement = _claim_statement(datetime.now(timezone.utc), batch_size=10)
    compiled = str(statement.compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE SKIP LOCKED" in compiled


@pytest.mark.parametrize(
    "dialect_name, dialect",
    [("postgresql", postgresql.dialect()), ("sqlite", sqlite.dialect())],
)
def test_enqueue_conflict_statement_is_supported_by_both_dialects(
    dialect_name,
    dialect,
):
    statement = _enqueue_statement(
        dialect_name,
        {"idempotency_key": "salary-received:compile"},
    )
    compiled = str(statement.compile(dialect=dialect))
    assert "ON CONFLICT" in compiled
    assert "DO NOTHING" in compiled


def test_successful_delivery_marks_row_sent_after_smtp(
    notification_sessions,
    monkeypatch,
):
    with notification_sessions() as db:
        user = _new_user(db)
        _enqueue(db, user, "salary-received:sent")
        db.commit()
        notification_id = db.scalar(
            select(NotificationOutbox.id).where(
                NotificationOutbox.idempotency_key == "salary-received:sent"
            )
        )

    calls = []

    def send_email(recipient, subject, message):
        calls.append((recipient, subject, message))

    monkeypatch.setattr(
        "app.services.notification_outbox_service.email_service.send_email",
        send_email,
    )
    with notification_sessions() as db:
        result = deliver_pending_notifications(
            db, now=datetime.now(timezone.utc)
        )

    assert result == {
        "sent": 1,
        "retrying": 0,
        "failed": 0,
        "stale_claims": 0,
    }
    assert len(calls) == 1
    assert _get_notification(notification_sessions, notification_id).status == "sent"


def test_notifications_are_claimed_one_at_a_time_before_each_send(
    notification_sessions,
    monkeypatch,
):
    with notification_sessions() as db:
        user = _new_user(db)
        for index in range(3):
            _enqueue(db, user, f"salary-received:one-at-a-time:{index}")
        db.commit()

    events = []
    claim_batch = _claim_batch

    def observe_claim_batch(session_factory, *, due_before, batch_size):
        events.append(("claim", batch_size))
        return claim_batch(
            session_factory,
            due_before=due_before,
            batch_size=batch_size,
        )

    def send_email(*_args):
        events.append(("send", None))

    monkeypatch.setattr(
        "app.services.notification_outbox_service._claim_batch",
        observe_claim_batch,
    )
    monkeypatch.setattr(
        "app.services.notification_outbox_service.email_service.send_email",
        send_email,
    )
    with notification_sessions() as db:
        result = deliver_pending_notifications(db)

    assert result["sent"] == 3
    assert events == [
        ("claim", 1),
        ("send", None),
        ("claim", 1),
        ("send", None),
        ("claim", 1),
        ("send", None),
        ("claim", 1),
    ]


def test_stale_claim_is_not_sent_after_claim_token_replaced(
    notification_sessions,
    monkeypatch,
):
    now = datetime.now(timezone.utc)
    with notification_sessions() as db:
        user = _new_user(db)
        _enqueue(db, user, "salary-received:stale-claim")
        db.commit()
        notification_id = db.scalar(
            select(NotificationOutbox.id).where(
                NotificationOutbox.idempotency_key == "salary-received:stale-claim"
            )
        )

    replacement_token = uuid.uuid4()

    def replace_claim_before_send(session_factory, notification):
        with notification_sessions() as db:
            row = db.get(NotificationOutbox, notification.id)
            row.claim_token = replacement_token
            row.claimed_at = now
            row.claim_expires_at = now + timedelta(minutes=3)
            db.commit()
        return False

    calls = []
    monkeypatch.setattr(
        "app.services.notification_outbox_service._renew_claim",
        replace_claim_before_send,
    )
    monkeypatch.setattr(
        "app.services.notification_outbox_service.email_service.send_email",
        lambda *_args: calls.append(True),
    )
    with notification_sessions() as db:
        result = deliver_pending_notifications(db, now=now)

    row = _get_notification(notification_sessions, notification_id)
    assert result["sent"] == 0
    assert result["stale_claims"] == 1
    assert calls == []
    assert row.status == "sending"
    assert row.claim_token == replacement_token


def test_lease_is_renewed_during_slow_delivery(
    notification_sessions,
    monkeypatch,
):
    now = datetime.now(timezone.utc)
    with notification_sessions() as db:
        user = _new_user(db)
        _enqueue(db, user, "salary-received:lease-renewal")
        db.commit()
        notification_id = db.scalar(
            select(NotificationOutbox.id).where(
                NotificationOutbox.idempotency_key
                == "salary-received:lease-renewal"
            )
        )

    renewal_completed = threading.Event()
    renewed_expiries = []
    renew_claim = _renew_claim

    def track_renewal(session_factory, notification):
        renewed = renew_claim(session_factory, notification)
        if renewed:
            with session_factory() as db:
                row = db.get(NotificationOutbox, notification.id)
                renewed_expiries.append(row.claim_expires_at)
            renewal_completed.set()
        return renewed

    monkeypatch.setattr(
        "app.services.notification_outbox_service.CLAIM_RENEW_INTERVAL",
        timedelta(milliseconds=10),
    )
    monkeypatch.setattr(
        "app.services.notification_outbox_service._renew_claim",
        track_renewal,
    )

    def wait_for_renewal(*_args):
        assert renewal_completed.wait(timeout=2)

    monkeypatch.setattr(
        "app.services.notification_outbox_service.email_service.send_email",
        wait_for_renewal,
    )
    with notification_sessions() as db:
        result = deliver_pending_notifications(db, now=now)

    assert result["sent"] == 1
    assert renewed_expiries
    assert renewed_expiries[0].replace(tzinfo=timezone.utc) > now + CLAIM_LEASE
    assert _get_notification(notification_sessions, notification_id).status == "sent"


def test_replaced_claim_token_cannot_be_renewed(notification_sessions):
    now = datetime.now(timezone.utc)
    original_token = uuid.uuid4()
    replacement_token = uuid.uuid4()
    with notification_sessions() as db:
        user = _new_user(db)
        row = NotificationOutbox(
            user_id=user.id,
            recipient_email=user.email,
            notification_type="salary_received",
            idempotency_key="salary-received:replaced-lease",
            subject="Salary received",
            message="Your salary payment was received.",
            status="sending",
            attempt_count=1,
            max_attempts=MAX_ATTEMPTS,
            claim_token=replacement_token,
            claimed_at=now,
            claim_expires_at=now + timedelta(minutes=3),
            next_attempt_at=now,
            last_attempt_at=now,
        )
        db.add(row)
        db.commit()
        notification_id = row.id
        existing_expiry = row.claim_expires_at

    stale_claim = _ClaimedNotification(
        id=notification_id,
        claim_token=original_token,
        recipient_email="outbox@example.com",
        subject="Salary received",
        message="Your salary payment was received.",
    )
    session_factory = notification_sessions
    assert _renew_claim(session_factory, stale_claim) is False
    row = _get_notification(notification_sessions, notification_id)
    assert row.claim_token == replacement_token
    assert row.claim_expires_at.replace(tzinfo=timezone.utc) == (
        existing_expiry.replace(tzinfo=timezone.utc)
    )


@pytest.mark.parametrize("smtp_fails", [False, True])
def test_lease_renewal_stops_after_smtp_returns_or_raises(
    notification_sessions,
    monkeypatch,
    smtp_fails,
):
    now = datetime.now(timezone.utc)
    with notification_sessions() as db:
        user = _new_user(db)
        _enqueue(db, user, f"salary-received:renew-stop:{smtp_fails}")
        db.commit()
        notification_id = db.scalar(
            select(NotificationOutbox.id).where(
                NotificationOutbox.idempotency_key
                == f"salary-received:renew-stop:{smtp_fails}"
            )
        )

    renewal_completed = threading.Event()
    renewals = []
    renew_claim = _renew_claim

    def track_renewal(session_factory, notification):
        renewed = renew_claim(session_factory, notification)
        renewals.append(renewed)
        if renewed:
            renewal_completed.set()
        return renewed

    monkeypatch.setattr(
        "app.services.notification_outbox_service.CLAIM_RENEW_INTERVAL",
        timedelta(milliseconds=10),
    )
    monkeypatch.setattr(
        "app.services.notification_outbox_service._renew_claim",
        track_renewal,
    )

    def finish_smtp(*_args):
        assert renewal_completed.wait(timeout=2)
        if smtp_fails:
            raise EmailDeliveryUnavailable("private SMTP response")

    monkeypatch.setattr(
        "app.services.notification_outbox_service.email_service.send_email",
        finish_smtp,
    )
    with notification_sessions() as db:
        result = deliver_pending_notifications(db, now=now)

    renewal_count_after_delivery = len(renewals)
    time.sleep(0.05)
    assert len(renewals) == renewal_count_after_delivery
    if smtp_fails:
        assert result["retrying"] == 1
        assert _get_notification(notification_sessions, notification_id).status == "pending"
    else:
        assert result["sent"] == 1
        assert _get_notification(notification_sessions, notification_id).status == "sent"


def test_expired_sending_claim_is_reclaimed_and_delivered(
    notification_sessions,
    monkeypatch,
):
    now = datetime.now(timezone.utc)
    with notification_sessions() as db:
        user = _new_user(db)
        row = NotificationOutbox(
            user_id=user.id,
            recipient_email=user.email,
            notification_type="salary_received",
            idempotency_key="salary-received:expired-claim",
            subject="Salary received",
            message="Your salary payment was received.",
            status="sending",
            attempt_count=1,
            max_attempts=MAX_ATTEMPTS,
            claim_token=uuid.uuid4(),
            claimed_at=now - timedelta(minutes=3),
            claim_expires_at=now - timedelta(minutes=1),
            next_attempt_at=now - timedelta(minutes=4),
            last_attempt_at=now - timedelta(minutes=3),
        )
        db.add(row)
        db.commit()
        notification_id = row.id

    calls = []
    monkeypatch.setattr(
        "app.services.notification_outbox_service.email_service.send_email",
        lambda *_args: calls.append(True),
    )
    with notification_sessions() as db:
        result = deliver_pending_notifications(db, now=now)

    row = _get_notification(notification_sessions, notification_id)
    assert result["sent"] == 1
    assert len(calls) == 1
    assert row.status == "sent"
    assert row.attempt_count == 2
    assert row.claim_token is None


def test_smtp_failures_use_safe_category_and_exponential_retry(
    notification_sessions,
    monkeypatch,
):
    now = datetime.now(timezone.utc)
    with notification_sessions() as db:
        user = _new_user(db)
        _enqueue(db, user, "salary-received:retry")
        db.commit()
        notification_id = db.scalar(
            select(NotificationOutbox.id).where(
                NotificationOutbox.idempotency_key == "salary-received:retry"
            )
        )

    calls = []
    failure_times = []

    def fail_twice_then_succeed(*_args):
        calls.append(True)
        if len(calls) <= 2:
            failure_times.append(datetime.now(timezone.utc))
            raise EmailDeliveryUnavailable("sensitive SMTP server response")

    monkeypatch.setattr(
        "app.services.notification_outbox_service.email_service.send_email",
        fail_twice_then_succeed,
    )

    with notification_sessions() as db:
        first = deliver_pending_notifications(db, now=now)
    row = _get_notification(notification_sessions, notification_id)
    assert first["retrying"] == 1
    assert row.status == "pending"
    assert row.attempt_count == 1
    assert row.last_error_category == "email_delivery_unavailable"
    assert "sensitive SMTP server response" not in row.last_error_category
    assert row.next_attempt_at.replace(tzinfo=timezone.utc) >= (
        failure_times[0] + BASE_RETRY_DELAY
    )

    second_time = row.next_attempt_at.replace(tzinfo=timezone.utc)
    with notification_sessions() as db:
        second = deliver_pending_notifications(db, now=second_time)
    row = _get_notification(notification_sessions, notification_id)
    assert second["retrying"] == 1
    assert row.attempt_count == 2
    assert row.next_attempt_at.replace(tzinfo=timezone.utc) >= (
        failure_times[1] + BASE_RETRY_DELAY * 2
    )

    with notification_sessions() as db:
        not_due = deliver_pending_notifications(db, now=second_time)
    assert not_due["sent"] == 0
    assert len(calls) == 2

    with notification_sessions() as db:
        final = deliver_pending_notifications(
            db, now=second_time + BASE_RETRY_DELAY * 2
        )
    assert final["sent"] == 1
    assert len(calls) == 3
    assert _get_notification(notification_sessions, notification_id).status == "sent"


def test_slow_smtp_failure_schedules_retry_from_failure_time(
    notification_sessions,
    monkeypatch,
):
    retry_delay = timedelta(milliseconds=20)
    monkeypatch.setattr(
        "app.services.notification_outbox_service.BASE_RETRY_DELAY",
        retry_delay,
    )
    with notification_sessions() as db:
        user = _new_user(db)
        _enqueue(db, user, "salary-received:slow-failure")
        db.commit()
        notification_id = db.scalar(
            select(NotificationOutbox.id).where(
                NotificationOutbox.idempotency_key
                == "salary-received:slow-failure"
            )
        )

    calls = []
    failure_times = []
    invocation_cutoff = datetime.now(timezone.utc)

    def slow_smtp_failure(*_args):
        calls.append(True)
        time.sleep(retry_delay.total_seconds() + 0.03)
        failure_times.append(datetime.now(timezone.utc))
        raise EmailDeliveryUnavailable("SMTP temporarily unavailable")

    monkeypatch.setattr(
        "app.services.notification_outbox_service.email_service.send_email",
        slow_smtp_failure,
    )
    with notification_sessions() as db:
        result = deliver_pending_notifications(db, now=invocation_cutoff)

    row = _get_notification(notification_sessions, notification_id)
    next_attempt_at = row.next_attempt_at
    if next_attempt_at.tzinfo is None:
        next_attempt_at = next_attempt_at.replace(tzinfo=timezone.utc)

    assert result["retrying"] == 1
    assert calls == [True]
    assert row.status == "pending"
    assert next_attempt_at >= failure_times[0] + retry_delay
    assert next_attempt_at > invocation_cutoff


def test_expired_claim_at_attempt_limit_is_marked_failed_without_sending(
    notification_sessions,
    monkeypatch,
):
    now = datetime.now(timezone.utc)
    with notification_sessions() as db:
        user = _new_user(db)
        row = NotificationOutbox(
            user_id=user.id,
            recipient_email=user.email,
            notification_type="salary_received",
            idempotency_key="salary-received:exhausted",
            subject="Salary received",
            message="Your salary payment was received.",
            status="sending",
            attempt_count=MAX_ATTEMPTS,
            max_attempts=MAX_ATTEMPTS,
            claim_token=uuid.uuid4(),
            claimed_at=now - timedelta(minutes=3),
            claim_expires_at=now - timedelta(minutes=1),
            next_attempt_at=now - timedelta(minutes=4),
            last_attempt_at=now - timedelta(minutes=3),
        )
        db.add(row)
        db.commit()
        notification_id = row.id

    calls = []
    monkeypatch.setattr(
        "app.services.notification_outbox_service.email_service.send_email",
        lambda *_args: calls.append(True),
    )
    with notification_sessions() as db:
        result = deliver_pending_notifications(db, now=now)

    row = _get_notification(notification_sessions, notification_id)
    assert result["failed"] == 1
    assert calls == []
    assert row.status == "failed"
    assert row.last_error_category == "attempts_exhausted"
    assert row.claim_token is None


def test_retry_delay_is_capped():
    assert _retry_delay(1) == BASE_RETRY_DELAY
    assert _retry_delay(100) == MAX_RETRY_DELAY
