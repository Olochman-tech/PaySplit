
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.main import app
from app.core.database import SessionLocal
from app.models.user import User


client = TestClient(app)


def test_user_registration_and_login():
    email = f"test-{uuid.uuid4().hex}@example.com"
    password = "SecurePass123"

    registration_data = {
        "first_name": "Test",
        "last_name": "Customer",
        "email": email,
        "password": password,
        "confirm_password": password
    }

    try:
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

        assert login_response.status_code == 200

        token = login_response.json()["access_token"]

        assert token

        profile_response = client.get(
            "/api/v1/auth/me",
            headers={
                "Authorization": f"Bearer {token}"
            }
        )

        assert profile_response.status_code == 200

        profile = profile_response.json()

        assert profile["email"] == email
        assert profile["first_name"] == "Test"
        assert "password_hash" not in profile

        update_response = client.patch(
            "/api/v1/auth/me",
            headers={
                "Authorization": f"Bearer {token}"
            },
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

    finally:
        with SessionLocal() as db:
            db.execute(
                delete(User).where(User.email == email)
            )
            db.commit()
