import os

import httpx
from dotenv import load_dotenv


load_dotenv()

BYTID_BASE_URL = "https://api.bytid.com/v1"


class BytidAPIError(Exception):
    pass


def get_bytid_headers() -> dict:
    api_key = os.getenv("BYTID_API_KEY")

    if not api_key:
        raise BytidAPIError(
            "Bytid API key is not configured."
        )

    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }


def create_kyc_request(
    reference: str,
    document_type: str
) -> dict:

    headers = get_bytid_headers()

    payload = {
        "reference": reference,
        "id_types": [document_type.lower()]
    }

    try:
        response = httpx.post(
            f"{BYTID_BASE_URL}/kyc/requests",
            headers=headers,
            json=payload,
            timeout=30
        )

        response.raise_for_status()
        result = response.json()

    except httpx.HTTPError as error:
        raise BytidAPIError(
            "Could not connect to Bytid."
        ) from error

    except ValueError as error:
        raise BytidAPIError(
            "Bytid returned an invalid response."
        ) from error

    if not result.get("success"):
        raise BytidAPIError(
            "Bytid could not create the verification request."
        )

    data = result.get("data", {})

    if not data.get("id") or not data.get("url"):
        raise BytidAPIError(
            "Bytid returned an incomplete verification request."
        )

    return {
        "request_id": data["id"],
        "verification_url": data["url"],
        "status": data.get("status", "pending")
    }


def get_kyc_request(
    request_id: str
) -> dict:

    headers = get_bytid_headers()

    try:
        response = httpx.get(
            f"{BYTID_BASE_URL}/kyc/requests/{request_id}",
            headers=headers,
            timeout=30
        )

        response.raise_for_status()
        result = response.json()

    except httpx.HTTPError as error:
        raise BytidAPIError(
            "Could not retrieve the Bytid verification result."
        ) from error

    except ValueError as error:
        raise BytidAPIError(
            "Bytid returned an invalid verification response."
        ) from error

    if not result.get("success"):
        raise BytidAPIError(
            "Bytid could not retrieve the verification result."
        )

    data = result.get("data")

    if not isinstance(data, dict):
        raise BytidAPIError(
            "Bytid returned an incomplete verification result."
        )

    if data.get("id") != request_id:
        raise BytidAPIError(
            "Bytid returned a mismatched verification request."
        )

    return data