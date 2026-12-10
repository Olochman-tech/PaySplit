import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.services import email_service
from app.core.security import hash_password
from app.models.email_action_token import EmailActionToken
from app.models.user import User


TOKEN_LIFETIME = {
    "email_verification": timedelta(hours=24),
    "password_reset": timedelta(minutes=30),
}
MAX_TOKEN_REQUESTS_PER_HOUR = 5


def issue_email_action_token(db: Session, user: User, purpose: str) -> None:
    if purpose not in TOKEN_LIFETIME:
        raise ValueError("Unsupported email action.")

    now = datetime.now(timezone.utc)
    recent_count = int(db.scalar(
        select(func.count(EmailActionToken.id)).where(
            EmailActionToken.user_id == user.id,
            EmailActionToken.purpose == purpose,
            EmailActionToken.created_at >= now - timedelta(hours=1),
        )
    ) or 0)
    if recent_count >= MAX_TOKEN_REQUESTS_PER_HOUR:
        raise ValueError("Too many requests. Try again later.")

    db.execute(
        update(EmailActionToken)
        .where(
            EmailActionToken.user_id == user.id,
            EmailActionToken.purpose == purpose,
            EmailActionToken.consumed_at.is_(None),
        )
        .values(consumed_at=now)
    )
    raw_token = secrets.token_urlsafe(32)
    token = EmailActionToken(
        user_id=user.id,
        purpose=purpose,
        token_hash=hashlib.sha256(raw_token.encode("utf-8")).hexdigest(),
        expires_at=now + TOKEN_LIFETIME[purpose],
    )
    db.add(token)
    db.commit()

    label = "Verify your PaySplit email" if purpose == "email_verification" else "Reset your PaySplit password"
    try:
        email_service.send_email(
            user.email,
            label,
            f"Your one-time PaySplit token is:\n\n{raw_token}\n\n"
            "It expires soon and can be used once. If you did not request this, ignore this message.",
        )
    except Exception:
        # Never leave a token usable when its delivery failed.
        db.execute(
            update(EmailActionToken)
            .where(EmailActionToken.id == token.id)
            .values(consumed_at=datetime.now(timezone.utc))
        )
        db.commit()
        raise


def consume_email_verification_token(db: Session, raw_token: str) -> User:
    token = _consume_token(db, raw_token, "email_verification")
    user = db.scalar(select(User).where(User.id == token.user_id).with_for_update())
    if user is None:
        raise ValueError("This token is invalid or expired.")
    user.is_email_verified = True
    _invalidate_user_tokens(db, user.id, "email_verification")
    db.commit()
    return user


def consume_password_reset_token(db: Session, raw_token: str, new_password: str) -> None:
    token = _consume_token(db, raw_token, "password_reset")
    user = db.scalar(select(User).where(User.id == token.user_id).with_for_update())
    if user is None:
        raise ValueError("This token is invalid or expired.")
    user.password_hash = hash_password(new_password)
    _invalidate_user_tokens(db, user.id, "password_reset")
    db.commit()


def _consume_token(db: Session, raw_token: str, purpose: str) -> EmailActionToken:
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    token = db.scalar(
        select(EmailActionToken)
        .where(
            EmailActionToken.token_hash == token_hash,
            EmailActionToken.purpose == purpose,
            EmailActionToken.consumed_at.is_(None),
            EmailActionToken.expires_at > datetime.now(timezone.utc),
        )
        .with_for_update()
    )
    if token is None:
        raise ValueError("This token is invalid or expired.")
    token.consumed_at = datetime.now(timezone.utc)
    return token


def _invalidate_user_tokens(db: Session, user_id, purpose: str) -> None:
    now = datetime.now(timezone.utc)
    db.execute(
        update(EmailActionToken)
        .where(
            EmailActionToken.user_id == user_id,
            EmailActionToken.purpose == purpose,
            EmailActionToken.consumed_at.is_(None),
        )
        .values(consumed_at=now)
    )
