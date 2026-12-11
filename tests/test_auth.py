
import uuid

import pytest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.main import app
from app.core.database import get_db
from app.models.base import Base
from app.models.user import User
from app.models.kyc import KYC
from app.models.webhook_event import WebhookEvent
from tests.helpers import latest_email_token, verify_latest_registered_email


@pytest.fixture
def auth_test_environment():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool
    )

    Base.metadata.create_all(bind=engine)

    TestingSessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False
    )

    def override_get_db():
        db = TestingSessionLocal()

        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as client:
        yield client, TestingSessionLocal

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def test_user_registration_and_login(
    auth_test_environment
):
    client, SessionLocal = auth_test_environment

    email = f"test-{uuid.uuid4().hex}@example.com"
    password = "SecurePass123"

    registration_data = {
        "first_name": "Test",
        "last_name": "Customer",
        "email": email,
        "password": password,
        "confirm_password": password
    }

    registration_response = client.post(
        "/api/v1/auth/register",
        json=registration_data
    )

    assert registration_response.status_code == 201

    registration_result = registration_response.json()

    assert registration_result["email"] == email
    assert "password_hash" not in registration_result

    login_response = client.post(
        "/api/v1/auth/login",
        json={
            "email": email,
            "password": password
        }
    )

    assert login_response.status_code == 403
    verify_latest_registered_email(client)
    login_response = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login_response.status_code == 200

    token = login_response.json()["access_token"]

    assert token

    headers = {
        "Authorization": f"Bearer {token}"
    }

    profile_response = client.get(
        "/api/v1/auth/me",
        headers=headers
    )

    assert profile_response.status_code == 200

    profile = profile_response.json()

    assert profile["email"] == email
    assert profile["first_name"] == "Test"
    assert "password_hash" not in profile

    update_response = client.patch(
        "/api/v1/auth/me",
        headers=headers,
        json={
            "first_name": "Samuel",
            "phone_number": "08012345678",
            "country_code": "NG"
        }
    )

    assert update_response.status_code == 200

    updated_profile = update_response.json()

    assert updated_profile["first_name"] == "Samuel"
    assert updated_profile["phone_number"] == "08012345678"
    assert updated_profile["country_code"] == "NG"
    assert updated_profile["last_name"] == "Customer"

    forbidden_email_change = client.patch(
        "/api/v1/auth/me", headers=headers, json={"email": "new@example.com"}
    )
    assert forbidden_email_change.status_code == 422

    unauthenticated_response = client.get(
        "/api/v1/auth/me"
    )

    assert unauthenticated_response.status_code == 401

    wrong_password_response = client.post(
        "/api/v1/auth/login",
        json={
            "email": email,
            "password": "WrongPass123"
        }
    )

    assert wrong_password_response.status_code == 401

    duplicate_response = client.post(
        "/api/v1/auth/register",
        json=registration_data
    )

    assert duplicate_response.status_code == 409

    with SessionLocal() as db:
        user = db.scalar(
            select(User).where(User.email == email)
        )

        assert user is not None
        assert user.first_name == "Samuel"


def test_registration_sends_hashed_single_use_verification_email(auth_test_environment):
    import hashlib

    from app.models.email_action_token import EmailActionToken

    client, SessionLocal = auth_test_environment
    email = f"verify-{uuid.uuid4().hex}@example.com"
    password = "SecurePass123"
    response = client.post(
        "/api/v1/auth/register",
        json={
            "first_name": "Verify",
            "last_name": "Tester",
            "email": email,
            "password": password,
            "confirm_password": password,
        },
    )

    assert response.status_code == 201
    assert response.json()["is_email_verified"] is False
    assert "token" not in response.json()
    outbox = client.app.state.test_email_outbox
    assert len(outbox) == 1
    assert outbox[0]["recipient"] == email
    assert outbox[0]["subject"] == "Verify your PaySplit email"

    raw_token = latest_email_token(client)
    assert raw_token not in response.text
    assert client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    ).status_code == 403
    with SessionLocal() as db:
        user = db.query(User).filter_by(email=email).one()
        token = db.query(EmailActionToken).filter_by(user_id=user.id).one()
        assert token.token_hash == hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        assert token.consumed_at is None
        assert user.is_email_verified is False

    verified = client.post(
        "/api/v1/auth/email-verification/confirm",
        json={"token": raw_token},
    )
    assert verified.status_code == 200
    assert client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    ).status_code == 200
    with SessionLocal() as db:
        user = db.query(User).filter_by(email=email).one()
        token = db.query(EmailActionToken).filter_by(user_id=user.id).one()
        assert user.is_email_verified is True
        assert token.consumed_at is not None

    repeated = client.post(
        "/api/v1/auth/email-verification/confirm",
        json={"token": raw_token},
    )
    assert repeated.status_code == 400


def test_email_verification_request_is_generic_and_sends_a_token_for_existing_user(
    auth_test_environment,
):
    client, _ = auth_test_environment
    email = f"resend-{uuid.uuid4().hex}@example.com"
    password = "SecurePass123"
    registration = client.post(
        "/api/v1/auth/register",
        json={
            "first_name": "Resend",
            "last_name": "Tester",
            "email": email,
            "password": password,
            "confirm_password": password,
        },
    )
    assert registration.status_code == 201

    known = client.post(
        "/api/v1/auth/email-verification/request",
        json={"email": email},
    )
    unknown = client.post(
        "/api/v1/auth/email-verification/request",
        json={"email": f"missing-{uuid.uuid4().hex}@example.com"},
    )

    assert known.status_code == unknown.status_code == 202
    assert known.json() == unknown.json()
    assert len(client.app.state.test_email_outbox) == 2
    assert client.post(
        "/api/v1/auth/email-verification/confirm",
        json={"token": latest_email_token(client)},
    ).status_code == 200


def test_password_reset_is_generic_and_one_time(auth_test_environment):
    client, _ = auth_test_environment
    email = f"reset-{uuid.uuid4().hex}@example.com"
    password = "SecurePass123"
    registration = client.post(
        "/api/v1/auth/register",
        json={
            "first_name": "Reset",
            "last_name": "Tester",
            "email": email,
            "password": password,
            "confirm_password": password,
        },
    )
    assert registration.status_code == 201
    verify_latest_registered_email(client)

    known = client.post("/api/v1/auth/password-reset/request", json={"email": email})
    unknown = client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": f"missing-{uuid.uuid4().hex}@example.com"},
    )
    assert known.status_code == unknown.status_code == 202
    assert known.json() == unknown.json()
    token = latest_email_token(client)
    reset_payload = {
        "token": token,
        "new_password": "ChangedPass456",
        "confirm_password": "ChangedPass456",
    }
    reset = client.post("/api/v1/auth/password-reset/confirm", json=reset_payload)
    repeated = client.post("/api/v1/auth/password-reset/confirm", json=reset_payload)

    assert reset.status_code == 200
    assert repeated.status_code == 400
    assert client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    ).status_code == 401
    assert client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "ChangedPass456"},
    ).status_code == 200


def test_password_change_validates_current_password_and_updates_password(
    auth_test_environment,
):
    client, _ = auth_test_environment
    email = f"change-{uuid.uuid4().hex}@example.com"
    password = "SecurePass123"
    registration = client.post(
        "/api/v1/auth/register",
        json={
            "first_name": "Change",
            "last_name": "Tester",
            "email": email,
            "password": password,
            "confirm_password": password,
        },
    )
    assert registration.status_code == 201
    verify_latest_registered_email(client)
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    mismatch = client.post(
        "/api/v1/auth/password/change",
        headers=headers,
        json={
            "current_password": password,
            "new_password": "ChangedPass456",
            "confirm_password": "DifferentPass789",
        },
    )
    same_password = client.post(
        "/api/v1/auth/password/change",
        headers=headers,
        json={
            "current_password": password,
            "new_password": password,
            "confirm_password": password,
        },
    )
    wrong_current_password = client.post(
        "/api/v1/auth/password/change",
        headers=headers,
        json={
            "current_password": "WrongPass456",
            "new_password": "ChangedPass456",
            "confirm_password": "ChangedPass456",
        },
    )
    changed = client.post(
        "/api/v1/auth/password/change",
        headers=headers,
        json={
            "current_password": password,
            "new_password": "ChangedPass456",
            "confirm_password": "ChangedPass456",
        },
    )

    assert mismatch.status_code == 422
    assert same_password.status_code == 422
    assert wrong_current_password.status_code == 400
    assert changed.status_code == 200
    assert client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    ).status_code == 401
    assert client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "ChangedPass456"},
    ).status_code == 200
