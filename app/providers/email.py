import base64
import logging
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage as MimeMessage
from email.utils import formataddr

import httpx

from app.core.config import settings
from app.providers.ports import EmailMessage

logger = logging.getLogger("paysplit.email")

MAILJET_SEND_URL = "https://api.mailjet.com/v3.1/send"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"


def _mime(sender: str, message: EmailMessage) -> MimeMessage:
    mime = MimeMessage()
    mime["From"] = sender
    mime["To"] = formataddr((message.to_name, message.to_email))
    mime["Subject"] = message.subject
    mime.set_content(message.text)
    return mime


class GmailApiEmailProvider:
    """Gmail API over HTTPS (port 443), for hosts that block SMTP ports such as Render's free plan.

    Uses a long-lived OAuth refresh token (scope gmail.send) from scripts/gmail_oauth.py.
    """

    def __init__(self, client_id: str, client_secret: str, refresh_token: str,
                 sender_email: str, sender_name: str, timeout: float = 10) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._refresh_token = refresh_token
        self._sender = formataddr((sender_name, sender_email))
        self._timeout = timeout
        self._access_token = ""
        self._expires_at = 0.0
        self._lock = threading.Lock()

    def _token(self) -> str:
        with self._lock:
            if time.monotonic() < self._expires_at - 60:
                return self._access_token
            response = httpx.post(GOOGLE_TOKEN_URL, timeout=self._timeout, data={
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "refresh_token": self._refresh_token,
                "grant_type": "refresh_token",
            })
            if response.status_code >= 400:
                raise RuntimeError(f"token refresh failed status={response.status_code} body={response.text[:200]}")
            body = response.json()
            self._access_token = body["access_token"]
            self._expires_at = time.monotonic() + int(body.get("expires_in", 3600))
            return self._access_token

    def send(self, message: EmailMessage) -> None:
        raw = base64.urlsafe_b64encode(_mime(self._sender, message).as_bytes()).decode()
        try:
            response = httpx.post(GMAIL_SEND_URL, json={"raw": raw}, timeout=self._timeout,
                                  headers={"Authorization": f"Bearer {self._token()}"})
        except (httpx.HTTPError, RuntimeError, KeyError) as exc:
            logger.error("Gmail API send failed subject=%r error=%s %s", message.subject, type(exc).__name__, exc)
            return
        if response.status_code >= 400:
            logger.error("Gmail API send failed subject=%r status=%s body=%s",
                         message.subject, response.status_code, response.text[:300])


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
        return _mime(self._sender, message)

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
                    # AUTH PLAIN only: smtplib's login() falls back to AUTH LOGIN after a 535,
                    # which Gmail answers by dropping the connection and hiding the real error.
                    server.ehlo()
                    server.user, server.password = self._username, self._password
                    server.auth("PLAIN", server.auth_plain)
                server.send_message(self._build(message))
        except (smtplib.SMTPException, OSError) as exc:
            # Never log the body: it can contain verification or reset codes.
            detail = ""
            if isinstance(exc, smtplib.SMTPResponseException):
                detail = f" code={exc.smtp_code} reply={exc.smtp_error[:120]!r}"
            logger.error("SMTP send failed subject=%r error=%s%s", message.subject, type(exc).__name__, detail)


class ConsoleEmailProvider:
    """Development fallback when no email provider is configured."""

    def send(self, message: EmailMessage) -> None:
        if settings.environment == "production":
            logger.warning("Email not sent (no email provider configured) subject=%r", message.subject)
            return
        print(f"\n--- EMAIL to {message.to_email}: {message.subject}\n{message.text}\n---\n", flush=True)


def build_email_provider() -> MailjetEmailProvider | GmailApiEmailProvider | SmtpEmailProvider | ConsoleEmailProvider:
    if not settings.email_from:
        return ConsoleEmailProvider()
    if settings.mailjet_api_key and settings.mailjet_secret_key:
        return MailjetEmailProvider(
            settings.mailjet_api_key, settings.mailjet_secret_key, settings.email_from, settings.email_from_name
        )
    if settings.gmail_client_id and settings.gmail_client_secret and settings.gmail_refresh_token:
        return GmailApiEmailProvider(
            settings.gmail_client_id,
            settings.gmail_client_secret,
            settings.gmail_refresh_token,
            settings.email_from,
            settings.email_from_name,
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
