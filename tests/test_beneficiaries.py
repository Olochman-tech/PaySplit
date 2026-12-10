import uuid

import pytest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.main import app
from app.core.database import get_db
from app.models.base import Base
from app.services import beneficiary_service
from tests.helpers import verify_latest_registered_email


@pytest.fixture
def beneficiary_test_environment(monkeypatch):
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

    def fake_resolve_bank_account(account_number, bank_code):
        return {
            "account_name": "Test Customer",
            "account_number_last4": account_number[-4:]
        }

    def fake_create_transfer_recipient(
        account_name,
        account_number,
        bank_code
    ):
        return {
            "recipient_code": f"RCP_{uuid.uuid4().hex}",
            "account_name": account_name,
            "account_number_last4": account_number[-4:]
        }

    monkeypatch.setattr(
        beneficiary_service,
        "resolve_bank_account",
        fake_resolve_bank_account
    )

    monkeypatch.setattr(
        beneficiary_service,
        "create_transfer_recipient",
        fake_create_transfer_recipient
    )

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as client:
        yield client

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def create_authenticated_user(client):
    email = f"user-{uuid.uuid4().hex}@example.com"
    password = "SecurePass123"

    registration = client.post(
        "/api/v1/auth/register",
        json={
            "first_name": "Test",
            "last_name": "User",
            "email": email,
            "password": password,
            "confirm_password": password
        }
    )

    assert registration.status_code == 201
    verify_latest_registered_email(client)

    login = client.post(
        "/api/v1/auth/login",
        json={
            "email": email,
            "password": password
        }
    )

    assert login.status_code == 200

    return {
        "Authorization": f"Bearer {login.json()['access_token']}"
    }


def test_create_and_list_beneficiaries(
    beneficiary_test_environment
):
    client = beneficiary_test_environment
    headers = create_authenticated_user(client)

    response = client.post(
        "/api/v1/beneficiaries",
        headers=headers,
        json={
            "name": "My Landlord",
            "category": "Rent",
            "bank_name": "Test Bank",
            "bank_code": "057",
            "account_number": "1000000001",
            "narration": "Monthly rent"
        }
    )

    assert response.status_code == 201

    beneficiary = response.json()

    assert beneficiary["name"] == "My Landlord"
    assert beneficiary["category"] == "Rent"
    assert beneficiary["account_name"] == "Test Customer"
    assert beneficiary["account_number_last4"] == "0001"
    assert "recipient_code" not in beneficiary
    assert "account_number" not in beneficiary

    list_response = client.get(
        "/api/v1/beneficiaries",
        headers=headers
    )

    assert list_response.status_code == 200
    assert len(list_response.json()) == 1


def test_users_cannot_access_each_others_beneficiaries(
    beneficiary_test_environment
):
    client = beneficiary_test_environment

    first_user = create_authenticated_user(client)
    second_user = create_authenticated_user(client)

    response = client.post(
        "/api/v1/beneficiaries",
        headers=first_user,
        json={
            "name": "Family Account",
            "category": "Family",
            "bank_name": "Test Bank",
            "bank_code": "057",
            "account_number": "1000000001"
        }
    )

    assert response.status_code == 201

    first_list = client.get(
        "/api/v1/beneficiaries",
        headers=first_user
    )

    second_list = client.get(
        "/api/v1/beneficiaries",
        headers=second_user
    )

    assert len(first_list.json()) == 1
    assert second_list.json() == []


def test_beneficiary_endpoints_require_authentication(
    beneficiary_test_environment
):
    client = beneficiary_test_environment

    list_response = client.get("/api/v1/beneficiaries")

    create_response = client.post(
        "/api/v1/beneficiaries",
        json={
            "name": "Savings",
            "category": "Personal",
            "bank_name": "Test Bank",
            "bank_code": "057",
            "account_number": "1000000001"
        }
    )

    assert list_response.status_code == 401
    assert create_response.status_code == 401
