import uuid

import pytest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.main import app
from app.core.database import get_db
from app.models.base import Base
from app.models.kyc import KYC
from app.models.user import User
from tests.helpers import verify_latest_registered_email


@pytest.fixture
def split_rule_test_environment():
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


def create_wallet(client, headers):
    response = client.post(
        "/api/v1/wallets",
        headers=headers,
        json={
            "name": "Emergency Fund",
            "category": "Emergency"
        }
    )

    assert response.status_code == 201
    return response.json()


def create_rule(client, headers, wallet_id, value=20):
    return client.post(
        "/api/v1/split-rules",
        headers=headers,
        json={
            "destination_type": "wallet",
            "destination_id": wallet_id,
            "allocation_type": "percentage",
            "value": value,
            "priority": 2
        }
    )


def approve_user_kyc(client, headers):
    token = headers["Authorization"].replace("Bearer ", "")
    from app.core.security import verify_access_token

    user_id = verify_access_token(token)

    db_override = app.dependency_overrides[get_db]
    db = next(db_override())

    try:
        kyc = db.scalar(
            select(KYC).where(KYC.user_id == user_id)
        )

        if kyc is None:
            kyc = KYC(
                user_id=user_id,
                document_type="bvn",
                status="approved",
                provider="test"
            )
            db.add(kyc)
        else:
            kyc.status = "approved"

        db.commit()
    finally:
        db.close()


def test_create_and_list_split_rules(split_rule_test_environment):
    client = split_rule_test_environment
    headers = create_authenticated_user(client)
    wallet = create_wallet(client, headers)

    response = create_rule(client, headers, wallet["id"])

    assert response.status_code == 201

    rule = response.json()

    assert rule["destination_type"] == "wallet"
    assert rule["destination_id"] == wallet["id"]
    assert rule["allocation_type"] == "percentage"
    assert rule["value"] == 20
    assert rule["priority"] == 2
    assert rule["status"] == "draft"

    listing = client.get(
        "/api/v1/split-rules",
        headers=headers
    )

    assert listing.status_code == 200
    assert len(listing.json()) == 1
    assert listing.json()[0]["id"] == rule["id"]


def test_update_and_change_split_rule_status(split_rule_test_environment):
    client = split_rule_test_environment
    headers = create_authenticated_user(client)
    wallet = create_wallet(client, headers)

    created = create_rule(client, headers, wallet["id"])
    rule_id = created.json()["id"]

    update = client.patch(
        f"/api/v1/split-rules/{rule_id}",
        headers=headers,
        json={
            "allocation_type": "fixed",
            "value": 500000,
            "priority": 1
        }
    )

    assert update.status_code == 200
    assert update.json()["allocation_type"] == "fixed"
    assert update.json()["value"] == 500000
    assert update.json()["priority"] == 1

    rejected_activation = client.patch(
        f"/api/v1/split-rules/{rule_id}/status",
        headers=headers,
        json={"status": "active"}
    )

    assert rejected_activation.status_code == 400

    approve_user_kyc(client, headers)

    activate = client.patch(
        f"/api/v1/split-rules/{rule_id}/status",
        headers=headers,
        json={"status": "active"}
    )

    assert activate.status_code == 200
    assert activate.json()["status"] == "active"

    pause = client.patch(
        f"/api/v1/split-rules/{rule_id}/status",
        headers=headers,
        json={"status": "paused"}
    )

    assert pause.status_code == 200
    assert pause.json()["status"] == "paused"


def test_duplicate_destination_rule_is_rejected(
    split_rule_test_environment
):
    client = split_rule_test_environment
    headers = create_authenticated_user(client)
    wallet = create_wallet(client, headers)

    first = create_rule(client, headers, wallet["id"])
    second = create_rule(client, headers, wallet["id"])

    assert first.status_code == 201
    assert second.status_code == 400


def test_users_cannot_access_each_others_split_rules(
    split_rule_test_environment
):
    client = split_rule_test_environment

    first_user = create_authenticated_user(client)
    second_user = create_authenticated_user(client)

    wallet = create_wallet(client, first_user)
    created = create_rule(client, first_user, wallet["id"])

    assert created.status_code == 201

    rule_id = created.json()["id"]

    second_user_list = client.get(
        "/api/v1/split-rules",
        headers=second_user
    )

    second_user_update = client.patch(
        f"/api/v1/split-rules/{rule_id}",
        headers=second_user,
        json={"value": 30}
    )

    assert second_user_list.status_code == 200
    assert second_user_list.json() == []
    assert second_user_update.status_code == 400


def test_percentage_rule_cannot_exceed_100(
    split_rule_test_environment
):
    client = split_rule_test_environment
    headers = create_authenticated_user(client)
    wallet = create_wallet(client, headers)

    response = create_rule(client, headers, wallet["id"], value=101)

    assert response.status_code == 422


def test_fixed_rule_cannot_be_changed_to_invalid_percentage(
    split_rule_test_environment
):
    client = split_rule_test_environment
    headers = create_authenticated_user(client)
    wallet = create_wallet(client, headers)

    created = client.post(
        "/api/v1/split-rules",
        headers=headers,
        json={
            "destination_type": "wallet",
            "destination_id": wallet["id"],
            "allocation_type": "fixed",
            "value": 150,
            "priority": 2
        }
    )

    assert created.status_code == 201

    rule_id = created.json()["id"]

    update = client.patch(
        f"/api/v1/split-rules/{rule_id}",
        headers=headers,
        json={"allocation_type": "percentage"}
    )

    assert update.status_code == 400


def test_split_rule_endpoints_require_authentication(
    split_rule_test_environment
):
    client = split_rule_test_environment

    listing = client.get("/api/v1/split-rules")

    creation = client.post(
        "/api/v1/split-rules",
        json={
            "destination_type": "wallet",
            "destination_id": str(uuid.uuid4()),
            "allocation_type": "percentage",
            "value": 20,
            "priority": 2
        }
    )

    assert listing.status_code == 401
    assert creation.status_code == 401
