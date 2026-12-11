import os

from urllib.parse import quote

import re

import httpx
from dotenv import load_dotenv
from app.core.paystack_config import (
    PaystackConfigurationError,
    get_paystack_secret_key,
)


load_dotenv()

PAYSTACK_BASE_URL = "https://api.paystack.co"


class PaystackAPIError(Exception):
    pass


class PaystackTransferRejected(PaystackAPIError):
    """Paystack definitively rejected a transfer initiation request."""


class PaystackTransferUncertain(PaystackAPIError):
    """The transfer request may have reached Paystack; do not resubmit it."""


def get_paystack_headers() -> dict:
    try:
        secret_key = get_paystack_secret_key()
    except PaystackConfigurationError as error:
        raise PaystackAPIError(str(error)) from error

    return {
        "Authorization": f"Bearer {secret_key}",
        "Content-Type": "application/json"
    }


def resolve_bank_account(
    account_number: str,
    bank_code: str
) -> dict:
    if not account_number.isdigit() or len(account_number) != 10:
        raise PaystackAPIError(
            "A valid 10-digit Nigerian account number is required."
        )

    try:
        response = httpx.get(
            f"{PAYSTACK_BASE_URL}/bank/resolve",
            headers=get_paystack_headers(),
            params={
                "account_number": account_number,
                "bank_code": bank_code
            },
            timeout=15
        )

        response.raise_for_status()
        result = response.json()

    except httpx.HTTPError as error:
        raise PaystackAPIError(
            "Could not resolve the bank account."
        ) from error

    except ValueError as error:
        raise PaystackAPIError(
            "Paystack returned an invalid response."
        ) from error

    if not result.get("status") or not isinstance(result.get("data"), dict):
        raise PaystackAPIError(
            "Paystack could not verify this bank account."
        )

    data = result["data"]

    if not data.get("account_name"):
        raise PaystackAPIError(
            "Paystack did not return an account name."
        )

    return {
        "account_name": data["account_name"],
        "account_number_last4": account_number[-4:]
    }


def create_transfer_recipient(
    account_name: str,
    account_number: str,
    bank_code: str
) -> dict:
    if not account_number.isdigit() or len(account_number) != 10:
        raise PaystackAPIError(
            "A valid 10-digit Nigerian account number is required."
        )

    payload = {
        "type": "nuban",
        "name": account_name,
        "account_number": account_number,
        "bank_code": bank_code,
        "currency": "NGN"
    }

    try:
        response = httpx.post(
            f"{PAYSTACK_BASE_URL}/transferrecipient",
            headers=get_paystack_headers(),
            json=payload,
            timeout=15
        )

        response.raise_for_status()
        result = response.json()

    except httpx.HTTPError as error:
        raise PaystackAPIError(
            "Could not create the Paystack transfer recipient."
        ) from error

    except ValueError as error:
        raise PaystackAPIError(
            "Paystack returned an invalid response."
        ) from error

    if not result.get("status") or not isinstance(result.get("data"), dict):
        raise PaystackAPIError(
            "Paystack could not create the transfer recipient."
        )

    data = result["data"]
    recipient_code = data.get("recipient_code")

    if not recipient_code:
        raise PaystackAPIError(
            "Paystack returned an incomplete recipient response."
        )

    return {
        "recipient_code": recipient_code,
        "account_name": account_name,
        "account_number_last4": account_number[-4:]
    }


def initialize_transaction(
    email: str,
    amount_kobo: int,
    reference: str,
    metadata: dict
) -> dict:
    if amount_kobo <= 0:
        raise PaystackAPIError("Payment amount must be greater than zero.")

    try:
        response = httpx.post(
            f"{PAYSTACK_BASE_URL}/transaction/initialize",
            headers=get_paystack_headers(),
            json={
                "email": email,
                "amount": amount_kobo,
                "currency": "NGN",
                "reference": reference,
                "metadata": metadata
            },
            timeout=15
        )
        response.raise_for_status()
        result = response.json()

    except httpx.HTTPError as error:
        raise PaystackAPIError(
            "Could not initialize the salary payment."
        ) from error
    except ValueError as error:
        raise PaystackAPIError(
            "Paystack returned an invalid response."
        ) from error

    data = result.get("data")

    if not result.get("status") or not isinstance(data, dict):
        raise PaystackAPIError(
            "Paystack could not initialize the payment."
        )

    if not data.get("authorization_url") or data.get("reference") != reference:
        raise PaystackAPIError(
            "Paystack returned incomplete payment details."
        )

    return {
        "authorization_url": data["authorization_url"],
        "reference": data["reference"]
    }


def verify_transaction(reference: str) -> dict:
    try:
        response = httpx.get(
            f"{PAYSTACK_BASE_URL}/transaction/verify/{reference}",
            headers=get_paystack_headers(),
            timeout=15
        )
        response.raise_for_status()
        result = response.json()

    except httpx.HTTPError as error:
        raise PaystackAPIError(
            "Could not verify the Paystack transaction."
        ) from error
    except ValueError as error:
        raise PaystackAPIError(
            "Paystack returned an invalid verification response."
        ) from error

    data = result.get("data")

    if not result.get("status") or not isinstance(data, dict):
        raise PaystackAPIError(
            "Paystack could not verify the transaction."
        )

    return data


def initiate_transfer(
    amount_kobo: int,
    recipient_code: str,
    reference: str,
    reason: str | None = None,
) -> dict:
    """Queue a Paystack transfer. A queued response is not payout confirmation."""
    if not isinstance(amount_kobo, int) or isinstance(amount_kobo, bool) or amount_kobo <= 0:
        raise PaystackTransferRejected("Transfer amount must be positive integer kobo.")
    if not recipient_code or not isinstance(reference, str) or not re.fullmatch(r"[a-z0-9_-]{16,50}", reference):
        raise PaystackTransferRejected("A recipient and deterministic reference are required.")

    payload = {
        "source": "balance",
        "amount": amount_kobo,
        "recipient": recipient_code,
        "reference": reference,
        "currency": "NGN",
    }
    if reason:
        payload["reason"] = reason[:100]

    try:
        response = httpx.post(
            f"{PAYSTACK_BASE_URL}/transfer",
            headers=get_paystack_headers(),
            json=payload,
            timeout=20,
        )
        response.raise_for_status()
        result = response.json()
    except httpx.HTTPStatusError as error:
        if error.response.status_code in {400, 422}:
            raise PaystackTransferRejected("Paystack rejected the transfer request.") from error
        raise PaystackTransferUncertain("Paystack transfer outcome is uncertain.") from error
    except httpx.RequestError as error:
        raise PaystackTransferUncertain("Paystack transfer outcome is uncertain.") from error
    except ValueError as error:
        raise PaystackTransferUncertain("Paystack returned an unreadable transfer response.") from error

    if not isinstance(result, dict) or not result.get("status"):
        raise PaystackTransferRejected("Paystack did not accept the transfer request.")
    data = result.get("data")
    if not isinstance(data, dict) or data.get("reference") != reference:
        raise PaystackTransferUncertain("Paystack returned incomplete transfer details.")
    return data


def verify_transfer(reference: str) -> dict:
    """Fetch Paystack's current transfer status by our stable reference."""
    try:
        response = httpx.get(
            f"{PAYSTACK_BASE_URL}/transfer/verify/{quote(reference, safe='')}",
            headers=get_paystack_headers(),
            timeout=15,
        )
        response.raise_for_status()
        result = response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise PaystackAPIError("Could not verify the Paystack transfer.") from error

    if not isinstance(result, dict):
        raise PaystackAPIError("Paystack returned an invalid transfer response.")
    data = result.get("data")
    if not result.get("status") or not isinstance(data, dict):
        raise PaystackAPIError("Paystack could not verify the transfer.")
    return data
