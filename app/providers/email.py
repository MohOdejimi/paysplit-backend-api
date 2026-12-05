import logging
import smtplib
import ssl
from email.message import EmailMessage as MimeMessage
from email.utils import formataddr

import httpx

from app.core.config import settings
from app.providers.ports import EmailMessage

logger = logging.getLogger("paysplit.email")

MAILJET_SEND_URL = "https://api.mailjet.com/v3.1/send"


class MailjetEmailProvider:
    """Mailjet Send API v3.1. The sender must be validated in Mailjet (the signup address is by default)."""

    def __init__(self, api_key: str, secret_key: str, sender_email: str, sender_name: str, timeout: float = 10) -> None:
        self._auth = (api_key, secret_key)
        self._sender = {"Email": sender_email, "Name": sender_name}
        self._timeout = timeout

    def send(self, message: EmailMessage) -> None:
        payload = {
            "Messages": [
                {
                    "From": self._sender,
                    "To": [{"Email": message.to_email, "Name": message.to_name}],
                    "Subject": message.subject,
                    "TextPart": message.text,
                }
            ]
        }
        try:
            response = httpx.post(MAILJET_SEND_URL, auth=self._auth, json=payload, timeout=self._timeout)
        except httpx.HTTPError as exc:
            logger.error("Mailjet send failed subject=%r error=%s", message.subject, type(exc).__name__)
            return
        if response.status_code >= 400:
            # Mailjet's error body describes the request problem without echoing the email text.
            logger.error("Mailjet send failed subject=%r status=%s body=%s",
                         message.subject, response.status_code, response.text[:500])


class SmtpEmailProvider:
    """Works with any SMTP relay: Gmail (app password), Mailtrap, SES, etc.

    Port 465 uses implicit TLS; any other port upgrades with STARTTLS.
    """

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        sender_email: str,
        sender_name: str,
        timeout: float = 10,
    ) -> None:
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._sender = formataddr((sender_name, sender_email))
        self._timeout = timeout

    def _build(self, message: EmailMessage) -> MimeMessage:
        mime = MimeMessage()
        mime["From"] = self._sender
        mime["To"] = formataddr((message.to_name, message.to_email))
        mime["Subject"] = message.subject
        mime.set_content(message.text)
        return mime

    def send(self, message: EmailMessage) -> None:
        context = ssl.create_default_context()
        try:
            if self._port == 465:
                server = smtplib.SMTP_SSL(self._host, self._port, timeout=self._timeout, context=context)
            else:
                server = smtplib.SMTP(self._host, self._port, timeout=self._timeout)
            with server:
                if self._port != 465:
                    server.starttls(context=context)
                if self._username:
                    server.login(self._username, self._password)
                server.send_message(self._build(message))
        except (smtplib.SMTPException, OSError) as exc:
            # Never log the body: it can contain verification or reset codes.
            logger.error("SMTP send failed subject=%r error=%s", message.subject, type(exc).__name__)


class ConsoleEmailProvider:
    """Development fallback when no email provider is configured."""

    def send(self, message: EmailMessage) -> None:
        if settings.environment == "production":
            logger.warning("Email not sent (no email provider configured) subject=%r", message.subject)
            return
        print(f"\n--- EMAIL to {message.to_email}: {message.subject}\n{message.text}\n---\n", flush=True)


def build_email_provider() -> MailjetEmailProvider | SmtpEmailProvider | ConsoleEmailProvider:
    if not settings.email_from:
        return ConsoleEmailProvider()
    if settings.mailjet_api_key and settings.mailjet_secret_key:
        return MailjetEmailProvider(
            settings.mailjet_api_key, settings.mailjet_secret_key, settings.email_from, settings.email_from_name
        )
    if settings.smtp_host:
        return SmtpEmailProvider(
            settings.smtp_host,
            settings.smtp_port,
            settings.smtp_username,
            settings.smtp_password,
            settings.email_from,
            settings.email_from_name,
        )
    return ConsoleEmailProvider()
