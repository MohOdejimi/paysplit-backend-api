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
from app.core.deps import (  # noqa: E402
    get_db,
    get_email_provider,
    get_payment_router,
    get_session_factory,
    get_verification_router,
)
from app.core.rate_limit import limiter  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.main import app  # noqa: E402
from app.domain.kyc import KycStatus  # noqa: E402
from app.providers.payments import PaymentRouter  # noqa: E402
from app.providers.ports import (  # noqa: E402
    ProviderTransfer,
    TransferRequest,
    EmailMessage,
    KycJob,
    KycResult,
    Bank,
    KycSubmission,
    PaymentError,
    ResolvedAccount,
    VerificationError,
    VerifiedCharge,
    VirtualAccount,
    VirtualAccountRequest,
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


class FakePaymentProvider:
    name = "flutterwave"
    currency = "NGN"

    def __init__(self) -> None:
        self.requests: list[VirtualAccountRequest] = []
        self.charges: dict[str, VerifiedCharge] = {}
        self.provision_error: PaymentError | None = None
        self.verify_error: PaymentError | None = None
        self.verify_calls = 0
        self.banks = [Bank("044", "Access Bank"), Bank("058", "Guaranty Trust Bank"), Bank("057", "Zenith Bank")]
        self.accounts = {("044", "0690000032"): "Pastor Bright", ("058", "0123456789"): "Grace Okafor"}
        self.resolve_error: PaymentError | None = None
        self.bank_calls = 0
        self.resolve_calls = 0
        self.transfers: dict[str, ProviderTransfer] = {}  # by reference
        self.transfer_status = "pending"
        self.initiate_errors: list[PaymentError] = []
        self.lose_next_response = False  # create the transfer, then fail as if the response was lost
        self.lookup_error: PaymentError | None = None
        self.initiate_calls = 0

    def initiate_transfer(self, request: TransferRequest) -> ProviderTransfer:
        self.initiate_calls += 1
        if self.initiate_errors:
            raise self.initiate_errors.pop(0)
        if request.reference not in self.transfers:
            self.transfers[request.reference] = ProviderTransfer(
                str(900_000 + len(self.transfers)), request.reference, self.transfer_status,
                self.transfer_status.upper(), request.amount, request.currency, None)
        if self.lose_next_response:
            self.lose_next_response = False
            raise PaymentError("Flutterwave unreachable: ReadTimeout", retryable=True)
        return self.transfers[request.reference]

    def get_transfer(self, transfer_id: str) -> ProviderTransfer:
        found = next((t for t in self.transfers.values() if t.transfer_id == transfer_id), None)
        if found is None:
            raise PaymentError("Transfer not found", retryable=False, status_code=404)
        return found

    def find_transfer(self, reference: str) -> ProviderTransfer | None:
        if self.lookup_error:
            raise self.lookup_error
        return self.transfers.get(reference)

    def settle(self, reference: str, status: str, raw: str | None = None) -> ProviderTransfer:
        """Changes the provider-side status, as Flutterwave would before sending its webhook."""
        current = self.transfers[reference]
        self.transfers[reference] = updated = ProviderTransfer(
            current.transfer_id, reference, status, raw or status.upper(), current.amount, current.currency,
            "Simulated" if status != "succeeded" else "Successful")
        return updated

    def list_banks(self) -> list[Bank]:
        self.bank_calls += 1
        return list(self.banks)

    def resolve_account(self, bank_code: str, account_number: str) -> ResolvedAccount:
        self.resolve_calls += 1
        if self.resolve_error:
            raise self.resolve_error
        name = self.accounts.get((bank_code, account_number))
        if name is None:
            raise PaymentError("Sorry, recipient account could not be validated", retryable=False)
        return ResolvedAccount(account_number, name, bank_code)

    def provision_virtual_account(self, request: VirtualAccountRequest) -> VirtualAccount:
        if self.provision_error:
            raise self.provision_error
        self.requests.append(request)
        return VirtualAccount(account_number="0067100155", account_name=f"{request.first_name} {request.last_name}",
                              bank_name="Mock Bank", reference=request.reference,
                              order_ref=f"URF_{len(self.requests)}")

    def verify_transaction(self, transaction_id: str) -> VerifiedCharge:
        self.verify_calls += 1
        if self.verify_error:
            raise self.verify_error
        if transaction_id not in self.charges:
            raise PaymentError("No transaction was found for this id", retryable=False, status_code=400)
        return self.charges[transaction_id]


@pytest.fixture
def payment_provider() -> FakePaymentProvider:
    from app.services.beneficiary_service import clear_bank_cache
    clear_bank_cache()
    return FakePaymentProvider()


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
def client(session_factory, outbox, kyc_provider, payment_provider):
    def _get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_session_factory] = lambda: session_factory
    app.dependency_overrides[get_email_provider] = lambda: outbox
    app.dependency_overrides[get_verification_router] = lambda: VerificationRouter({"NG": kyc_provider})
    app.dependency_overrides[get_payment_router] = lambda: PaymentRouter({"NG": payment_provider})
    limiter.reset()
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
