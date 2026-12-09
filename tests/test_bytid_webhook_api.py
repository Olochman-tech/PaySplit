
import json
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
from app.services.bytid_service import BytidAPIError


@pytest.fixture
def webhook_test_environment(monkeypatch):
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

    monkeypatch.setattr(
        "app.api.bytid_webhook.verify_webhook_signature",
        lambda raw_body, signature: True
    )

    with TestClient(app) as client:
        yield client, TestingSessionLocal

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def create_kyc_record(session):
    user = User(
        first_name="Webhook",
        last_name="Tester",
        email=f"webhook-{uuid.uuid4().hex}@example.com",
        password_hash="test-password-hash"
    )

    session.add(user)
    session.flush()

    kyc = KYC(
        user_id=user.id,
        document_type="BVN",
        status="in_progress",
        provider="bytid",
        provider_reference="provider-req-123"
    )

    session.add(kyc)
    session.commit()
    session.refresh(kyc)

    return kyc


def send_webhook(client, event_id="evt-123"):
    payload = {
        "id": event_id,
        "type": "kyc.completed",
        "data": {
            "id": "provider-req-123",
            "reference": "paysplit-test-reference"
        }
    }

    return client.post(
        "/api/v1/webhooks/bytid",
        content=json.dumps(payload),
        headers={
            "Content-Type": "application/json",
            "Bytid-Signature": "test-signature",
            "Bytid-Event-Id": event_id,
            "Bytid-Event": "kyc.completed"
        }
    )


def verified_provider_result():
    return {
        "id": "provider-req-123",
        "outcome": "verified",
        "verification": {
            "status": "verified",
            "face_match": {
                "status": "matched",
                "liveness": "passed"
            }
        },
        "liveness": {
            "status": "passed"
        }
    }


def test_webhook_approves_kyc_and_ignores_duplicate(
    webhook_test_environment,
    monkeypatch
):
    client, SessionLocal = webhook_test_environment

    with SessionLocal() as db:
        create_kyc_record(db)

    calls = []

    def mock_get_kyc_request(request_id):
        calls.append(request_id)
        return verified_provider_result()

    monkeypatch.setattr(
        "app.api.bytid_webhook.get_kyc_request",
        mock_get_kyc_request
    )

    first_response = send_webhook(client)

    assert first_response.status_code == 200
    assert first_response.json()["kyc_status"] == "approved"

    duplicate_response = send_webhook(client)

    assert duplicate_response.status_code == 200
    assert duplicate_response.json()["duplicate"] is True

    assert len(calls) == 1

    with SessionLocal() as db:
        kyc = db.scalar(select(KYC))
        event = db.scalar(select(WebhookEvent))

        assert kyc.status == "approved"
        assert event.status == "processed"


def test_webhook_rejects_invalid_signature(
    webhook_test_environment,
    monkeypatch
):
    client, SessionLocal = webhook_test_environment

    monkeypatch.setattr(
        "app.api.bytid_webhook.verify_webhook_signature",
        lambda raw_body, signature: False
    )

    response = send_webhook(client)

    assert response.status_code == 401

    with SessionLocal() as db:
        event = db.scalar(select(WebhookEvent))
        assert event is None


def test_provider_failure_keeps_event_for_retry(
    webhook_test_environment,
    monkeypatch
):
    client, SessionLocal = webhook_test_environment

    with SessionLocal() as db:
        create_kyc_record(db)

    def mock_get_kyc_request(request_id):
        raise BytidAPIError("Provider unavailable")

    monkeypatch.setattr(
        "app.api.bytid_webhook.get_kyc_request",
        mock_get_kyc_request
    )

    response = send_webhook(client)

    assert response.status_code == 503

    with SessionLocal() as db:
        event = db.scalar(select(WebhookEvent))

        assert event is not None
        assert event.status == "received"


def test_missing_kyc_record_keeps_event_for_retry(
    webhook_test_environment,
    monkeypatch
):
    client, SessionLocal = webhook_test_environment

    monkeypatch.setattr(
        "app.api.bytid_webhook.get_kyc_request",
        lambda request_id: verified_provider_result()
    )

    response = send_webhook(client)

    assert response.status_code == 503

    with SessionLocal() as db:
        event = db.scalar(select(WebhookEvent))

        assert event is not None
        assert event.status == "received"


def test_incomplete_verification_does_not_approve_kyc(
    webhook_test_environment,
    monkeypatch
):
    client, SessionLocal = webhook_test_environment

    with SessionLocal() as db:
        create_kyc_record(db)

    incomplete_result = {
        "id": "provider-req-123",
        "outcome": "verified",
        "verification": {
            "status": "verified",
            "face_match": {
                "status": "matched",
                "liveness": "passed"
            }
        },
        "liveness": {
            "status": "pending"
        }
    }

    monkeypatch.setattr(
        "app.api.bytid_webhook.get_kyc_request",
        lambda request_id: incomplete_result
    )

    response = send_webhook(client)

    assert response.status_code == 200
    assert response.json()["kyc_status"] == "pending_review"

    with SessionLocal() as db:
        kyc = db.scalar(select(KYC))
        assert kyc.status == "pending_review"


def test_rejected_kyc_cannot_become_approved(
    webhook_test_environment,
    monkeypatch
):
    client, SessionLocal = webhook_test_environment

    with SessionLocal() as db:
        kyc = create_kyc_record(db)
        kyc.status = "rejected"
        db.commit()

    monkeypatch.setattr(
        "app.api.bytid_webhook.get_kyc_request",
        lambda request_id: verified_provider_result()
    )

    response = send_webhook(
        client,
        event_id="evt-late-verification"
    )

    assert response.status_code == 200
    assert response.json()["kyc_status"] == "rejected"

    with SessionLocal() as db:
        kyc = db.scalar(select(KYC))
        assert kyc.status == "rejected"



def test_unsupported_event_is_ignored_and_not_reprocessed(
    webhook_test_environment
):
    client, SessionLocal = webhook_test_environment

    payload = {
        "id": "evt-unsupported-123",
        "type": "customer.updated",
        "data": {}
    }

    headers = {
        "Content-Type": "application/json",
        "Bytid-Signature": "test-signature",
        "Bytid-Event-Id": "evt-unsupported-123",
        "Bytid-Event": "customer.updated"
    }

    first_response = client.post(
        "/api/v1/webhooks/bytid",
        json=payload,
        headers=headers
    )

    assert first_response.status_code == 200
    assert first_response.json()["ignored"] is True

    with SessionLocal() as db:
        event = db.scalar(select(WebhookEvent))

        assert event is not None
        assert event.event_type == "customer.updated"
        assert event.status == "ignored"

    duplicate_response = client.post(
        "/api/v1/webhooks/bytid",
        json=payload,
        headers=headers
    )

    assert duplicate_response.status_code == 200
    assert duplicate_response.json()["duplicate"] is True

    with SessionLocal() as db:
        events = db.scalars(select(WebhookEvent)).all()
        assert len(events) == 1
