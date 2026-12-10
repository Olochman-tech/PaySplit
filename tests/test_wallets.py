import uuid

import pytest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.main import app
from app.core.database import get_db
from app.models.base import Base
from tests.helpers import verify_latest_registered_email


@pytest.fixture
def wallet_test_environment():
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
        yield client

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def create_authenticated_user(client):
    email = f"user-{uuid.uuid4().hex}@example.com"
    password = "SecurePass123"

    registration_response = client.post(
        "/api/v1/auth/register",
        json={
            "first_name": "Test",
            "last_name": "User",
            "email": email,
            "password": password,
            "confirm_password": password
        }
    )

    assert registration_response.status_code == 201
    verify_latest_registered_email(client)

    login_response = client.post(
        "/api/v1/auth/login",
        json={
            "email": email,
            "password": password
        }
    )

    assert login_response.status_code == 200

    token = login_response.json()["access_token"]

    return {
        "Authorization": f"Bearer {token}"
    }


def test_create_and_list_wallets(wallet_test_environment):
    client = wallet_test_environment
    headers = create_authenticated_user(client)

    create_response = client.post(
        "/api/v1/wallets",
        headers=headers,
        json={
            "name": "Emergency Fund",
            "category": "Emergency",
            "description": "Money for unexpected expenses",
            "target_kobo": 50000000
        }
    )

    assert create_response.status_code == 201

    wallet = create_response.json()

    assert wallet["name"] == "Emergency Fund"
    assert wallet["category"] == "Emergency"
    assert wallet["target_kobo"] == 50000000
    assert "id" in wallet

    list_response = client.get(
        "/api/v1/wallets",
        headers=headers
    )

    assert list_response.status_code == 200
    assert len(list_response.json()) == 1
    assert list_response.json()[0]["id"] == wallet["id"]


def test_users_cannot_access_each_others_wallets(
    wallet_test_environment
):
    client = wallet_test_environment

    first_user_headers = create_authenticated_user(client)
    second_user_headers = create_authenticated_user(client)

    create_response = client.post(
        "/api/v1/wallets",
        headers=first_user_headers,
        json={
            "name": "Personal Savings",
            "category": "Savings"
        }
    )

    assert create_response.status_code == 201

    first_user_wallets = client.get(
        "/api/v1/wallets",
        headers=first_user_headers
    )

    second_user_wallets = client.get(
        "/api/v1/wallets",
        headers=second_user_headers
    )

    assert len(first_user_wallets.json()) == 1
    assert second_user_wallets.json() == []


def test_wallet_endpoints_require_authentication(
    wallet_test_environment
):
    client = wallet_test_environment

    list_response = client.get("/api/v1/wallets")

    create_response = client.post(
        "/api/v1/wallets",
        json={
            "name": "Savings",
            "category": "Savings"
        }
    )

    assert list_response.status_code == 401
    assert create_response.status_code == 401
