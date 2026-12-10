import pytest

from app.main import app
from app.services import email_service


@pytest.fixture(autouse=True)
def capture_test_emails(monkeypatch):
    outbox = []
    monkeypatch.setattr(
        email_service,
        "send_email",
        lambda recipient, subject, body: outbox.append({
            "recipient": recipient, "subject": subject, "body": body,
        }),
    )
    app.state.test_email_outbox = outbox
    yield outbox
    if hasattr(app.state, "test_email_outbox"):
        del app.state.test_email_outbox
