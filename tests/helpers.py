import re


def verify_latest_registered_email(client):
    token = latest_email_token(client)
    response = client.post(
        "/api/v1/auth/email-verification/confirm",
        json={"token": token},
    )
    assert response.status_code == 200, response.text


def latest_email_token(client):
    messages = getattr(client.app.state, "test_email_outbox", [])
    assert messages, "Expected a mocked email."
    match = re.search(
        r"one-time PaySplit token is:\s*([A-Za-z0-9_-]+)",
        messages[-1]["body"],
    )
    assert match, "The mocked message did not contain a one-time token."
    return match.group(1)
