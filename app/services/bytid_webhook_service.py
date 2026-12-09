
import hashlib
import hmac
import os
import time

from dotenv import load_dotenv


load_dotenv()


def verify_webhook_signature(
    raw_body: bytes,
    signature_header: str
) -> bool:

    secret = os.getenv("BYTID_WEBHOOK_SECRET")

    if not secret:
        return False

    try:
        parts = dict(
            item.split("=", 1)
            for item in signature_header.split(",")
        )

        timestamp = parts.get("t")
        received_signature = parts.get("v1")

        if not timestamp or not received_signature:
            return False

        timestamp_value = int(timestamp)

        if abs(time.time() - timestamp_value) > 300:
            return False

        signed_payload = (
            timestamp.encode("utf-8")
            + b"."
            + raw_body
        )

        expected_signature = hmac.new(
            secret.encode("utf-8"),
            signed_payload,
            hashlib.sha256
        ).hexdigest()

        return hmac.compare_digest(
            expected_signature,
            received_signature
        )

    except (ValueError, TypeError):
        return False
