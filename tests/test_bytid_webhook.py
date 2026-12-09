
import hashlib
import hmac

from app.services.bytid_webhook_service import (
    verify_webhook_signature
)


def create_signature(secret, timestamp, body):
    signed_payload = (
        str(timestamp).encode("utf-8")
        + b"."
        + body
    )

    signature = hmac.new(
        secret.encode("utf-8"),
        signed_payload,
        hashlib.sha256
    ).hexdigest()

    return f"t={timestamp},v1={signature}"


def test_valid_webhook_signature(monkeypatch):
    secret = "whsec_test_secret"
    timestamp = 1800000000
    body = b'{"event":"kyc.completed"}'

    monkeypatch.setenv("BYTID_WEBHOOK_SECRET", secret)
    monkeypatch.setattr(
        "app.services.bytid_webhook_service.time.time",
        lambda: timestamp
    )

    signature = create_signature(
        secret,
        timestamp,
        body
    )

    assert verify_webhook_signature(
        body,
        signature
    ) is True


def test_invalid_webhook_signature(monkeypatch):
    secret = "whsec_test_secret"
    timestamp = 1800000000
    body = b'{"event":"kyc.completed"}'

    monkeypatch.setenv("BYTID_WEBHOOK_SECRET", secret)
    monkeypatch.setattr(
        "app.services.bytid_webhook_service.time.time",
        lambda: timestamp
    )

    assert verify_webhook_signature(
        body,
        f"t={timestamp},v1=invalid_signature"
    ) is False


def test_expired_webhook_signature(monkeypatch):
    secret = "whsec_test_secret"
    timestamp = 1800000000
    current_time = timestamp + 600
    body = b'{"event":"kyc.completed"}'

    monkeypatch.setenv("BYTID_WEBHOOK_SECRET", secret)
    monkeypatch.setattr(
        "app.services.bytid_webhook_service.time.time",
        lambda: current_time
    )

    signature = create_signature(
        secret,
        timestamp,
        body
    )

    assert verify_webhook_signature(
        body,
        signature
    ) is False


def test_missing_webhook_secret(monkeypatch):
    monkeypatch.delenv(
        "BYTID_WEBHOOK_SECRET",
        raising=False
    )

    assert verify_webhook_signature(
        b'{"event":"kyc.completed"}',
        "t=1800000000,v1=anything"
    ) is False
