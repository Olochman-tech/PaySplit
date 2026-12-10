import os
import ssl
import smtplib
from email.message import EmailMessage


class EmailDeliveryUnavailable(RuntimeError):
    """Email delivery is not configured or failed."""


def send_email(recipient: str, subject: str, body: str) -> None:
    """Send a plain text message through the configured SMTP relay."""
    host = os.getenv("SMTP_HOST")
    sender = os.getenv("SMTP_FROM_EMAIL")
    if not host or not sender:
        raise EmailDeliveryUnavailable("Email delivery is not configured.")

    try:
        port = int(os.getenv("SMTP_PORT", "587"))
        username = os.getenv("SMTP_USERNAME")
        password = os.getenv("SMTP_PASSWORD")
        use_ssl = os.getenv("SMTP_USE_SSL", "false").lower() == "true"
        message = EmailMessage()
        message["From"] = sender
        message["To"] = recipient
        message["Subject"] = subject
        message.set_content(body)
        if use_ssl:
            client_context = smtplib.SMTP_SSL(
                host, port, timeout=10, context=ssl.create_default_context()
            )
        else:
            client_context = smtplib.SMTP(host, port, timeout=10)
        with client_context as client:
            if not use_ssl:
                client.starttls(context=ssl.create_default_context())
            if username and password:
                client.login(username, password)
            client.send_message(message)
    except (OSError, ValueError, smtplib.SMTPException) as error:
        raise EmailDeliveryUnavailable("Email delivery is unavailable.") from error
