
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
from app.models.webhook_event import WebhookEvent
from tests.helpers import verify_latest_registered_email


@pytest.fixture
def kyc_test_environment():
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


def test_kyc_submission_and_retrieval(
    kyc_test_environment,
    monkeypatch
):
    client, SessionLocal = kyc_test_environment

    email = f"kyc-{uuid.uuid4().hex}@example.com"
    password = "SecurePass123"

    def mock_create_kyc_request(reference, document_type):
        return {
            "request_id": "test-bytid-request-123",
            "verification_url": "https://example.com/test-verification",
            "status": "pending"
        }

    monkeypatch.setattr(
        "app.services.kyc_service.create_kyc_request",
        mock_create_kyc_request
    )

    unauthenticated_response = client.get(
        "/api/v1/kyc/me"
    )

    assert unauthenticated_response.status_code == 401

    registration_response = client.post(
        "/api/v1/auth/register",
        json={
            "first_name": "KYC",
            "last_name": "Tester",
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

    headers = {
        "Authorization": f"Bearer {token}"
    }

    submission_response = client.post(
        "/api/v1/kyc/submit",
        headers=headers,
        json={
            "document_type": "BVN"
        }
    )

    assert submission_response.status_code == 201

    submitted_record = submission_response.json()
    kyc_data = submitted_record["kyc"]

    assert kyc_data["document_type"] == "BVN"
    assert kyc_data["status"] == "in_progress"
    assert kyc_data["provider"] == "bytid"

    assert submitted_record["verification_url"] == (
        "https://example.com/test-verification"
    )

    assert "provider_reference" not in kyc_data

    duplicate_response = client.post(
        "/api/v1/kyc/submit",
        headers=headers,
        json={
            "document_type": "BVN"
        }
    )

    assert duplicate_response.status_code == 409

    profile_response = client.get(
        "/api/v1/kyc/me",
        headers=headers
    )

    assert profile_response.status_code == 200

    kyc_profile = profile_response.json()

    assert kyc_profile["document_type"] == "BVN"
    assert kyc_profile["status"] == "in_progress"
    assert kyc_profile["provider"] == "bytid"
    assert kyc_profile["user_id"] == kyc_data["user_id"]

    with SessionLocal() as db:
        user = db.query(User).filter(
            User.email == email
        ).first()

        assert user is not None

        kyc = db.query(KYC).filter(
            KYC.user_id == user.id
        ).first()

        assert kyc is not None
        assert kyc.status == "in_progress"

