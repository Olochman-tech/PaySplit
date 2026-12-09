from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.user import User
from app.schemas.user import UserCreate, UserProfileUpdate
from app.core.security import hash_password, verify_password


def register_user(db: Session, user_data: UserCreate) -> User:
    email = user_data.email.lower()

    existing_user = db.scalar(
        select(User).where(User.email == email)
    )

    if existing_user:
        raise ValueError("An account with this email already exists.")

    new_user = User(
        first_name=user_data.first_name.strip(),
        last_name=user_data.last_name.strip(),
        email=email,
        password_hash=hash_password(user_data.password)
    )

    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    return new_user


def authenticate_user(
    db: Session,
    email: str,
    password: str
) -> User | None:
    user = db.scalar(
        select(User).where(User.email == email.lower())
    )

    if user is None:
        return None

    if not verify_password(password, user.password_hash):
        return None

    return user


def update_user_profile(
    db: Session,
    user: User,
    profile_data: UserProfileUpdate
) -> User:
    changes = profile_data.model_dump(exclude_unset=True)

    for field, value in changes.items():
        if value is None:
            continue

        if field in ("first_name", "last_name"):
            value = value.strip()

        elif field == "country_code":
            value = value.upper()

        setattr(user, field, value)

    db.commit()
    db.refresh(user)

    return user
