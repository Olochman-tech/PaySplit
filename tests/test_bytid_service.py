
import httpx
import pytest

from app.services.bytid_service import (
    get_kyc_request,
    BytidAPIError
)


def create_mock_response(status_code, json_data, url):
    request = httpx.Request("GET", url)

    return httpx.Response(
        status_code,
        json=json_data,
        request=request
    )


def test_get_kyc_request_success(monkeypatch):
    request_id = "bytid-test-123"

    def mock_get(url, headers, timeout):
        assert url.endswith(
            f"/kyc/requests/{request_id}"
        )

        return create_mock_response(
            200,
            {
                "success": True,
                "data": {
                    "id": request_id,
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
            },
            url
        )

    monkeypatch.setattr(
        "app.services.bytid_service.httpx.get",
        mock_get
    )

    monkeypatch.setenv(
        "BYTID_API_KEY",
        "uvk_test_fake_key"
    )

    result = get_kyc_request(request_id)

    assert result["id"] == request_id
    assert result["outcome"] == "verified"


def test_get_kyc_request_rejects_mismatched_id(
    monkeypatch
):
    monkeypatch.setenv(
        "BYTID_API_KEY",
        "uvk_test_fake_key"
    )

    def mock_get(url, headers, timeout):
        return create_mock_response(
            200,
            {
                "success": True,
                "data": {
                    "id": "different-request",
                    "outcome": "verified"
                }
            },
            url
        )

    monkeypatch.setattr(
        "app.services.bytid_service.httpx.get",
        mock_get
    )

    with pytest.raises(BytidAPIError):
        get_kyc_request("expected-request")


def test_get_kyc_request_handles_provider_error(
    monkeypatch
):
    monkeypatch.setenv(
        "BYTID_API_KEY",
        "uvk_test_fake_key"
    )

    def mock_get(url, headers, timeout):
        return create_mock_response(
            500,
            {
                "success": False
            },
            url
        )

    monkeypatch.setattr(
        "app.services.bytid_service.httpx.get",
        mock_get
    )

    with pytest.raises(BytidAPIError):
        get_kyc_request("bytid-test-123")
