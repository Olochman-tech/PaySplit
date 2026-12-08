
import os

import httpx
from dotenv import load_dotenv


load_dotenv()

BYTID_BASE_URL = "https://api.bytid.com/v1"


class BytidAPIError(Exception):
    pass


def create_kyc_request(
    reference: str,
    document_type: str
) -> dict:

    api_key = os.getenv("BYTID_API_KEY")

    if not api_key:
        raise BytidAPIError(
            "Bytid API key is not configured."
        )

    payload = {
        "reference": reference,
        "id_types": [document_type.lower()]
    }

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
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

