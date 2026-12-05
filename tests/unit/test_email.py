import smtplib

import pytest

from app.providers import email as email_provider
from app.providers.ports import EmailMessage

MESSAGE = EmailMessage(to_email="ada@paysplit.dev", to_name="Ada L", subject="Verify", text="Your code is 123456")


class FakeSMTP:
    instances: list["FakeSMTP"] = []
    fail_login = False

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port = host, port
        self.calls: list[str] = []
        self.sent = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        self.calls.append("starttls")

    def ehlo(self):
        return 250, b"ok"

    def auth(self, mechanism, authobject):
        self.calls.append(f"auth:{mechanism}:{self.user}")
        if FakeSMTP.fail_login:
            raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")

    def auth_plain(self, challenge=None):
        return f"\0{self.user}\0{self.password}"

    def send_message(self, mime):
        self.sent.append(mime)


@pytest.fixture(autouse=True)
def fake_smtp(monkeypatch):
    FakeSMTP.instances = []
    FakeSMTP.fail_login = False
    monkeypatch.setattr(email_provider.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(email_provider.smtplib, "SMTP_SSL", FakeSMTP)


def provider(port=587):
    return email_provider.SmtpEmailProvider(
        "smtp.example.com", port, "me@example.com", "pw", "me@example.com", "PaySplit"
    )


def test_starttls_login_and_send():
    provider().send(MESSAGE)
    server = FakeSMTP.instances[0]
    assert server.calls == ["starttls", "auth:PLAIN:me@example.com"]
    mime = server.sent[0]
    assert mime["From"] == "PaySplit <me@example.com>"
    assert mime["To"] == "Ada L <ada@paysplit.dev>"
    assert mime["Subject"] == "Verify"
    assert "123456" in mime.get_content()


def test_port_465_uses_implicit_tls():
    provider(465).send(MESSAGE)
    assert FakeSMTP.instances[0].calls == ["auth:PLAIN:me@example.com"]


def test_failure_is_logged_without_body(caplog):
    FakeSMTP.fail_login = True
    provider().send(MESSAGE)
    assert "SMTPAuthenticationError code=535" in caplog.text
    assert "123456" not in caplog.text


def test_build_falls_back_to_console_without_smtp_host(monkeypatch):
    monkeypatch.setattr(email_provider.settings, "smtp_host", "")
    assert isinstance(email_provider.build_email_provider(), email_provider.ConsoleEmailProvider)
    monkeypatch.setattr(email_provider.settings, "smtp_host", "smtp.gmail.com")
    monkeypatch.setattr(email_provider.settings, "email_from", "me@gmail.com")
    assert isinstance(email_provider.build_email_provider(), email_provider.SmtpEmailProvider)


class FakeResponse:
    def __init__(self, status_code, text=""):
        self.status_code, self.text = status_code, text

    def json(self):
        import json

        return json.loads(self.text)


def test_mailjet_payload_and_auth(monkeypatch):
    calls = []
    monkeypatch.setattr(email_provider.httpx, "post",
                        lambda url, **kw: calls.append((url, kw)) or FakeResponse(200))
    email_provider.MailjetEmailProvider("pub", "priv", "me@example.com", "PaySplit").send(MESSAGE)
    url, kw = calls[0]
    assert url == "https://api.mailjet.com/v3.1/send"
    assert kw["auth"] == ("pub", "priv")
    msg = kw["json"]["Messages"][0]
    assert msg["From"] == {"Email": "me@example.com", "Name": "PaySplit"}
    assert msg["To"] == [{"Email": "ada@paysplit.dev", "Name": "Ada L"}]
    assert msg["Subject"] == "Verify" and msg["TextPart"] == MESSAGE.text


def test_mailjet_error_is_logged_without_body(monkeypatch, caplog):
    monkeypatch.setattr(email_provider.httpx, "post", lambda url, **kw: FakeResponse(401, '{"ErrorMessage":"bad key"}'))
    email_provider.MailjetEmailProvider("pub", "priv", "me@example.com", "PaySplit").send(MESSAGE)
    assert "status=401" in caplog.text
    assert "123456" not in caplog.text


def test_build_prefers_mailjet(monkeypatch):
    s = email_provider.settings
    monkeypatch.setattr(s, "email_from", "me@gmail.com")
    monkeypatch.setattr(s, "smtp_host", "smtp.gmail.com")
    monkeypatch.setattr(s, "mailjet_api_key", "pub")
    monkeypatch.setattr(s, "mailjet_secret_key", "priv")
    assert isinstance(email_provider.build_email_provider(), email_provider.MailjetEmailProvider)


def gmail_provider():
    return email_provider.GmailApiEmailProvider("cid", "csecret", "rtoken", "me@gmail.com", "PaySplit")


def test_gmail_refreshes_token_once_and_sends_raw_mime(monkeypatch):
    import base64

    calls = []

    def fake_post(url, **kw):
        calls.append((url, kw))
        if url == email_provider.GOOGLE_TOKEN_URL:
            return FakeResponse(200, '{"access_token": "at", "expires_in": 3600}')
        return FakeResponse(200, '{"id": "1"}')

    monkeypatch.setattr(email_provider.httpx, "post", fake_post)
    p = gmail_provider()
    p.send(MESSAGE)
    p.send(MESSAGE)

    token_calls = [c for c in calls if c[0] == email_provider.GOOGLE_TOKEN_URL]
    send_calls = [c for c in calls if c[0] == email_provider.GMAIL_SEND_URL]
    assert len(token_calls) == 1
    assert token_calls[0][1]["data"]["grant_type"] == "refresh_token"
    assert len(send_calls) == 2
    assert send_calls[0][1]["headers"]["Authorization"] == "Bearer at"
    raw = base64.urlsafe_b64decode(send_calls[0][1]["json"]["raw"]).decode()
    assert "To: Ada L <ada@paysplit.dev>" in raw
    assert "From: PaySplit <me@gmail.com>" in raw


def test_gmail_token_failure_is_logged_without_body(monkeypatch, caplog):
    monkeypatch.setattr(email_provider.httpx, "post", lambda url, **kw: FakeResponse(400, '{"error":"invalid_grant"}'))
    gmail_provider().send(MESSAGE)
    assert "Gmail API send failed" in caplog.text
    assert "invalid_grant" in caplog.text
    assert MESSAGE.text not in caplog.text


def test_build_prefers_gmail_over_smtp(monkeypatch):
    s = email_provider.settings
    monkeypatch.setattr(s, "email_from", "me@gmail.com")
    monkeypatch.setattr(s, "smtp_host", "smtp.gmail.com")
    monkeypatch.setattr(s, "mailjet_api_key", "")
    monkeypatch.setattr(s, "gmail_client_id", "cid")
    monkeypatch.setattr(s, "gmail_client_secret", "cs")
    monkeypatch.setattr(s, "gmail_refresh_token", "rt")
    assert isinstance(email_provider.build_email_provider(), email_provider.GmailApiEmailProvider)
