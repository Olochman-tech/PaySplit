
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import create_access_token
from app.core.dependencies import get_current_user
from app.models.user import User
from app.schemas.user import (
    UserCreate,
    UserLogin,
    UserResponse,
    TokenResponse,
    UserProfileUpdate
)
from app.services.user_service import (
    register_user,
    authenticate_user,
    update_user_profile
)
from app.services.email_action_service import (
    consume_email_verification_token,
    consume_password_reset_token,
    issue_email_action_token,
)
from app.services.email_service import EmailDeliveryUnavailable
from app.core.security import verify_password, hash_password
from app.schemas.user import EmailRequest, EmailTokenConfirm, PasswordResetConfirm, PasswordChange
from app.models.user import User as UserModel
from sqlalchemy import select


router = APIRouter(
    prefix="/api/v1/auth",
    tags=["Authentication"]
)


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED
)
def register(
    user_data: UserCreate,
    db: Session = Depends(get_db)
):
    try:
        new_user = register_user(db, user_data)
        try:
            issue_email_action_token(db, new_user, "email_verification")
        except EmailDeliveryUnavailable as error:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=(
                    "Account created, but verification email delivery is unavailable. "
                    "Request another verification email after delivery is restored."
                ),
            ) from error
        return new_user

    except ValueError as error:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(error)
        )

    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists."
        )


@router.post(
    "/login",
    response_model=TokenResponse
)
def login(
    login_data: UserLogin,
    db: Session = Depends(get_db)
):
    user = authenticate_user(
        db,
        login_data.email,
        login_data.password
    )

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"}
        )

    if not user.is_email_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Verify your email before signing in.",
        )

    access_token = create_access_token(user.id)

    return TokenResponse(
        access_token=access_token
    )


@router.post("/email-verification/request", status_code=status.HTTP_202_ACCEPTED)
def request_email_verification(
    request: EmailRequest,
    db: Session = Depends(get_db),
):
    user = db.scalar(select(UserModel).where(UserModel.email == str(request.email).lower()))
    if user is not None and not user.is_email_verified:
        try:
            issue_email_action_token(db, user, "email_verification")
        except Exception:
            db.rollback()
    return {"message": "If the account can be verified, instructions will be sent."}


@router.post("/email-verification/confirm")
def confirm_email_verification(
    request: EmailTokenConfirm,
    db: Session = Depends(get_db),
):
    try:
        consume_email_verification_token(db, request.token)
    except ValueError as error:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(error)) from error
    return {"message": "Email verified."}


@router.post("/password-reset/request", status_code=status.HTTP_202_ACCEPTED)
def request_password_reset(
    request: EmailRequest,
    db: Session = Depends(get_db),
):
    user = db.scalar(select(UserModel).where(UserModel.email == str(request.email).lower()))
    if user is not None:
        try:
            issue_email_action_token(db, user, "password_reset")
        except Exception:
            db.rollback()
    return {"message": "If the account exists, password reset instructions will be sent."}


@router.post("/password-reset/confirm")
def confirm_password_reset(
    request: PasswordResetConfirm,
    db: Session = Depends(get_db),
):
    try:
        consume_password_reset_token(db, request.token, request.new_password)
    except ValueError as error:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(error)) from error
    return {"message": "Password reset successfully."}


@router.post("/password/change")
def change_password(
    request: PasswordChange,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not verify_password(request.current_password, current_user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")
    current_user.password_hash = hash_password(request.new_password)
    db.commit()
    return {"message": "Password changed successfully."}


@router.get(
    "/me",
    response_model=UserResponse
)
def get_my_profile(
    current_user: User = Depends(get_current_user)
):
    return current_user


@router.patch(
    "/me",
    response_model=UserResponse
)
def update_my_profile(
    profile_data: UserProfileUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    return update_user_profile(
        db,
        current_user,
        profile_data
    )

