"""Shared Paystack credential configuration and mode validation."""
import os


class PaystackConfigurationError(ValueError):
    """Raised when Paystack environment configuration is invalid."""


def get_paystack_secret_key() -> str:
    """Return the configured key after validating an explicitly selected mode.

    When PAYSTACK_MODE is unset, retain the legacy behavior of accepting any
    non-empty key. Assessment and production environments should set the mode
    explicitly so a credential for the other mode is rejected.
    """
    mode_value = os.getenv("PAYSTACK_MODE")
    secret_key = os.getenv("PAYSTACK_SECRET_KEY")

    if not secret_key:
        raise PaystackConfigurationError("Paystack secret key is not configured.")

    if mode_value is None:
        return secret_key

    mode = mode_value.strip().lower()
    expected_prefixes = {"test": "sk_test_", "live": "sk_live_"}
    expected_prefix = expected_prefixes.get(mode)
    if expected_prefix is None:
        raise PaystackConfigurationError("PAYSTACK_MODE must be 'test' or 'live'.")

    if not secret_key.startswith(expected_prefix):
        raise PaystackConfigurationError(
            f"PAYSTACK_SECRET_KEY does not match the configured {mode} mode."
        )

    return secret_key
