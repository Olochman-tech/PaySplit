import os

import httpx
from dotenv import load_dotenv


load_dotenv()

PAYSTACK_BASE_URL = "https://api.paystack.co"


class PaystackAPIError(Exception):
    pass


def get_paystack_headers() -> dict:
    secret_key = os.getenv("PAYSTACK_SECRET_KEY")

    if not secret_key:
        raise PaystackAPIError(
            "Paystack secret key is not configured."
        )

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
