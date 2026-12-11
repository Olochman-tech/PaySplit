import pytest

from app.core.paystack_config import (
    PaystackConfigurationError,
    get_paystack_secret_key,
)


def test_valid_test_key_is_accepted_in_test_mode(monkeypatch):
    monkeypatch.setenv("PAYSTACK_MODE", "test")
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", "sk_test_test-only-placeholder")

    assert get_paystack_secret_key() == "sk_test_test-only-placeholder"


def test_live_key_is_rejected_in_test_mode_without_exposing_key(monkeypatch):
    key = "sk_live_live-only-placeholder"
    monkeypatch.setenv("PAYSTACK_MODE", "test")
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", key)

    with pytest.raises(PaystackConfigurationError) as exc_info:
        get_paystack_secret_key()

    assert key not in str(exc_info.value)


def test_valid_live_key_is_accepted_in_live_mode(monkeypatch):
    monkeypatch.setenv("PAYSTACK_MODE", "live")
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", "sk_live_live-only-placeholder")

    assert get_paystack_secret_key() == "sk_live_live-only-placeholder"


def test_test_key_is_rejected_in_live_mode_without_exposing_key(monkeypatch):
    key = "sk_test_test-only-placeholder"
    monkeypatch.setenv("PAYSTACK_MODE", "live")
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", key)

    with pytest.raises(PaystackConfigurationError) as exc_info:
        get_paystack_secret_key()

    assert key not in str(exc_info.value)


@pytest.mark.parametrize("mode", ["test", "live"])
def test_missing_key_is_rejected_when_mode_is_configured(monkeypatch, mode):
    monkeypatch.setenv("PAYSTACK_MODE", mode)
    monkeypatch.delenv("PAYSTACK_SECRET_KEY", raising=False)

    with pytest.raises(PaystackConfigurationError, match="not configured"):
        get_paystack_secret_key()


def test_unsupported_mode_is_rejected(monkeypatch):
    monkeypatch.setenv("PAYSTACK_MODE", "sandbox")
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", "sk_test_test-only-placeholder")

    with pytest.raises(PaystackConfigurationError, match="PAYSTACK_MODE"):
        get_paystack_secret_key()


def test_unset_mode_preserves_legacy_key_handling(monkeypatch):
    monkeypatch.delenv("PAYSTACK_MODE", raising=False)
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", "legacy-existing-key-format")

    assert get_paystack_secret_key() == "legacy-existing-key-format"
