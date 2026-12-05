import os

# Env vars take precedence over .env, so tests never depend on real secrets.
os.environ.update(
    {
        "ENVIRONMENT": "test",
        "SENTRY_DSN": "",
        "DATABASE_URL": "sqlite+pysqlite:///:memory:",
        "JWT_SECRET": "test-jwt-secret-0123456789abcdef0123456789abcdef",
        "SMTP_HOST": "",
        "GMAIL_CLIENT_ID": "",
        "GMAIL_CLIENT_SECRET": "",
        "GMAIL_REFRESH_TOKEN": "",
        "MAILJET_API_KEY": "",
        "MAILJET_SECRET_KEY": "",
        "FLW_WEBHOOK_HASH": "test-flw-hash",
        "SMILE_ID_PARTNER_ID": "1234",
        "SMILE_ID_API_KEY": "test-smile-key",
    }
)

import re  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import app.db.models  # noqa: E402,F401
from app.core.deps import get_db, get_email_provider, get_verification_router  # noqa: E402
from app.core.rate_limit import limiter  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.main import app  # noqa: E402
from app.domain.kyc import KycStatus  # noqa: E402
from app.providers.ports import (  # noqa: E402
    EmailMessage,
    KycJob,
    KycResult,
    KycSubmission,
    VerificationError,
)
from app.providers.smileid import map_status  # noqa: E402
from app.providers.verification import VerificationRouter  # noqa: E402


class FakeEmailProvider:
    def __init__(self) -> None:
        self.sent: list[EmailMessage] = []

    def send(self, message: EmailMessage) -> None:
        self.sent.append(message)

    def to(self, email: str) -> list[EmailMessage]:
        return [m for m in self.sent if m.to_email == email]

    def last_code(self, email: str) -> str:
        for message in reversed(self.to(email)):
            if match := re.search(r"\b(\d{6})\b", message.text):
                return match.group(1)
        raise AssertionError(f"no code emailed to {email}")


class FakeVerificationProvider:
    name = "smileid"

    def __init__(self) -> None:
        self.submissions: list[KycSubmission] = []
        self.verdicts: dict[str, str] = {}
        self.submit_error: VerificationError | None = None
        self.status_error: VerificationError | None = None
        self.status_calls = 0

    def supports(self, country: str, id_type: str) -> bool:
        return (country, id_type) == ("NG", "NIN")

    def submit_biometric_kyc(self, submission: KycSubmission) -> KycJob:
        if self.submit_error:
            raise self.submit_error
        self.submissions.append(submission)
        return KycJob(job_id=f"job-{len(self.submissions)}", provider_user_id="smile-user")

    def get_result(self, job_id: str) -> KycResult:
        self.status_calls += 1
        if self.status_error:
            raise self.status_error
        verdict = self.verdicts.get(job_id)
        if verdict is None:
            return KycResult(job_id, complete=False, status=KycStatus.PENDING_REVIEW, provider_result=None)
        return KycResult(job_id, complete=True, status=map_status(verdict), provider_result=verdict)


@pytest.fixture
def kyc_provider() -> FakeVerificationProvider:
    return FakeVerificationProvider()


@pytest.fixture
def session_factory():
    engine = create_engine(
        "sqlite+pysqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    engine.dispose()


@pytest.fixture
def db(session_factory):
    session = session_factory()
    yield session
    session.close()


@pytest.fixture
def outbox() -> FakeEmailProvider:
    return FakeEmailProvider()


@pytest.fixture
def client(session_factory, outbox, kyc_provider):
    def _get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_email_provider] = lambda: outbox
    app.dependency_overrides[get_verification_router] = lambda: VerificationRouter({"NG": kyc_provider})
    limiter.reset()
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
