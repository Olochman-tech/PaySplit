import hashlib
import hmac
import json
import uuid

import pytest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.main import app
from app.core.database import get_db
from app.models.base import Base
from app.models.user import User
from app.models.kyc import KYC
from app.models.salary_receipt import SalaryReceipt


@pytest.fixture
def salary_test_environment():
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


def register_and_login(client):
    email = f"salary-{uuid.uuid4().hex}@example.com"
    password = "SecurePass123"

    registration = client.post(
        "/api/v1/auth/register",
        json={
            "first_name": "Salary",
            "last_name": "Tester",
            "email": email,
            "password": password,
            "confirm_password": password
        }
    )

    assert registration.status_code == 201

    login = client.post(
        "/api/v1/auth/login",
        json={
            "email": email,
            "password": password
        }
    )

    assert login.status_code == 200

    return email, {
        "Authorization": f"Bearer {login.json()['access_token']}"
    }


def test_salary_payment_requires_approved_kyc(
    salary_test_environment
):
    client, SessionLocal = salary_test_environment

    _, headers = register_and_login(client)

    response = client.post(
        "/api/v1/salary/payments",
        headers=headers,
        json={"amount_naira": 5000}
    )

    assert response.status_code == 403
    assert "KYC" in response.json()["detail"]


def test_approved_user_can_initialize_salary_payment(
    salary_test_environment,
    monkeypatch
):
    client, SessionLocal = salary_test_environment

    email, headers = register_and_login(client)

    with SessionLocal() as db:
        user = db.query(User).filter(User.email == email).first()
        db.add(KYC(user_id=user.id, status="approved"))
        db.commit()

    def mock_initialize_transaction(
        email,
        amount_kobo,
        reference,
        metadata
    ):
        assert email
        assert amount_kobo == 500000
        assert metadata["type"] == "salary"

        return {
            "authorization_url": "https://checkout.example.com/test",
            "reference": reference
        }

    monkeypatch.setattr(
        "app.api.salary.initialize_transaction",
        mock_initialize_transaction
    )

    response = client.post(
        "/api/v1/salary/payments",
        headers=headers,
        json={"amount_naira": 5000}
    )

    assert response.status_code == 201

    data = response.json()

    assert data["status"] == "pending"
    assert data["authorization_url"] == (
        "https://checkout.example.com/test"
    )

    with SessionLocal() as db:
        receipt = db.query(SalaryReceipt).filter(
            SalaryReceipt.provider_reference == data["reference"]
        ).first()

        assert receipt is not None
        assert receipt.amount_kobo == 500000
        assert receipt.status == "pending"


def test_paystack_webhook_verifies_and_deduplicates_payment(
    salary_test_environment,
    monkeypatch
):
    client, SessionLocal = salary_test_environment

    secret = "test-paystack-secret"
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", secret)

    with SessionLocal() as db:
        user = User(
            first_name="Webhook",
            last_name="Tester",
            email=f"webhook-{uuid.uuid4().hex}@example.com",
            password_hash="test-password-hash"
        )
        db.add(user)
        db.flush()

        receipt = SalaryReceipt(
            user_id=user.id,
            provider="paystack",
            provider_reference="PAY-TEST-123",
            amount_kobo=250000,
            currency="NGN",
            status="pending"
        )
        db.add(receipt)
        db.commit()

    def mock_verify_transaction(reference):
        assert reference == "PAY-TEST-123"

        return {
            "status": "success",
            "reference": "PAY-TEST-123",
            "amount": 250000,
            "currency": "NGN",
            "id": 987654
        }

    monkeypatch.setattr(
        "app.api.paystack_webhook.verify_transaction",
        mock_verify_transaction
    )

    payload = {
        "event": "charge.success",
        "data": {
            "reference": "PAY-TEST-123",
            "id": 987654
        }
    }

    body = json.dumps(payload).encode("utf-8")

    signature = hmac.new(
        secret.encode("utf-8"),
        body,
        hashlib.sha512
    ).hexdigest()

    headers = {
        "x-paystack-signature": signature,
        "content-type": "application/json"
    }

    response = client.post(
        "/api/v1/webhooks/paystack",
        content=body,
        headers=headers
    )

    assert response.status_code == 200
    assert response.json()["status"] == "success"

    with SessionLocal() as db:
        receipt = db.query(SalaryReceipt).filter(
            SalaryReceipt.provider_reference == "PAY-TEST-123"
        ).first()

        assert receipt.status == "received"
        assert receipt.provider_transaction_id == "987654"
        assert receipt.received_at is not None

    duplicate = client.post(
        "/api/v1/webhooks/paystack",
        content=body,
        headers=headers
    )

    assert duplicate.status_code == 200
    assert duplicate.json()["status"] == "duplicate"
