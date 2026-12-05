import logging

import httpx

from app.core.config import settings
from app.providers.ports import EmailMessage

logger = logging.getLogger("paysplit.email")

BREVO_SEND_URL = "https://api.brevo.com/v3/smtp/email"


class BrevoEmailProvider:
    def __init__(self, api_key: str, sender_email: str, sender_name: str) -> None:
        self._api_key = api_key
        self._sender = {"email": sender_email, "name": sender_name}

    def send(self, message: EmailMessage) -> None:
        try:
            response = httpx.post(
                BREVO_SEND_URL,
                headers={"api-key": self._api_key, "accept": "application/json"},
                json={
                    "sender": self._sender,
                    "to": [{"email": message.to_email, "name": message.to_name}],
                    "subject": message.subject,
                    "textContent": message.text,
                },
                timeout=10,
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            # Never log the body: it can contain verification or reset codes.
            logger.error("Brevo send failed subject=%r error=%s", message.subject, exc)


class ConsoleEmailProvider:
    """Development fallback when BREVO_API_KEY is unset."""

    def send(self, message: EmailMessage) -> None:
        if settings.environment == "production":
            logger.warning("Email not sent (no BREVO_API_KEY) subject=%r", message.subject)
            return
        print(f"\n--- EMAIL to {message.to_email}: {message.subject}\n{message.text}\n---\n", flush=True)


def build_email_provider() -> BrevoEmailProvider | ConsoleEmailProvider:
    if settings.brevo_api_key and settings.email_from:
        return BrevoEmailProvider(settings.brevo_api_key, settings.email_from, settings.email_from_name)
    return ConsoleEmailProvider()
