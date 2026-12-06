from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol


@dataclass(frozen=True)
class EmailMessage:
    to_email: str
    to_name: str
    subject: str
    text: str


class EmailProvider(Protocol):
    def send(self, message: EmailMessage) -> None: ...


@dataclass(frozen=True)
class KycSubmission:
    reference: str
    country: str
    id_type: str
    id_number: str
    first_name: str
    last_name: str
    date_of_birth: date
    email: str
    phone: str | None
    selfie_image: bytes
    liveness_images: list[bytes]
    consent_at: datetime


@dataclass(frozen=True)
class KycJob:
    job_id: str
    provider_user_id: str | None


@dataclass(frozen=True)
class KycResult:
    job_id: str
    complete: bool
    status: str  # normalized KycStatus
    provider_result: str | None  # provider's raw verdict, e.g. clear/block
    reason: str | None = None


class VerificationError(Exception):
    def __init__(self, message: str, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


class VerificationProvider(Protocol):
    name: str

    def supports(self, country: str, id_type: str) -> bool: ...

    def submit_biometric_kyc(self, submission: KycSubmission) -> KycJob: ...

    def get_result(self, job_id: str) -> KycResult: ...


class PaymentError(Exception):
    def __init__(self, message: str, retryable: bool, status_code: int | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code


@dataclass(frozen=True)
class VirtualAccountRequest:
    reference: str
    email: str
    first_name: str
    last_name: str
    phone: str | None
    nin: str
    currency: str


@dataclass(frozen=True)
class VirtualAccount:
    account_number: str
    account_name: str
    bank_name: str
    reference: str
    order_ref: str | None


@dataclass(frozen=True)
class VerifiedCharge:
    transaction_id: str
    status: str  # pending | succeeded | failed
    amount: int  # minor units
    currency: str
    tx_ref: str | None
    flw_ref: str | None
    customer_email: str | None
    payer_name: str | None
    narration: str | None


@dataclass(frozen=True)
class Bank:
    code: str
    name: str


@dataclass(frozen=True)
class ResolvedAccount:
    account_number: str
    account_name: str
    bank_code: str
    simulated: bool = False  # test mode only: provider lookup was down, name is a placeholder


@dataclass(frozen=True)
class TransferRequest:
    reference: str
    amount: int  # minor units
    currency: str
    bank_code: str
    account_number: str
    account_name: str
    narration: str | None


@dataclass(frozen=True)
class ProviderTransfer:
    transfer_id: str
    reference: str
    status: str  # pending | succeeded | failed | reversed
    raw_status: str | None
    amount: int | None  # minor units
    currency: str | None
    message: str | None


class PaymentProvider(Protocol):
    name: str
    currency: str

    def list_banks(self) -> list[Bank]: ...

    def resolve_account(self, bank_code: str, account_number: str) -> ResolvedAccount: ...

    def provision_virtual_account(self, request: VirtualAccountRequest) -> VirtualAccount: ...

    def verify_transaction(self, transaction_id: str) -> VerifiedCharge: ...

    def initiate_transfer(self, request: TransferRequest) -> ProviderTransfer: ...

    def get_transfer(self, transfer_id: str) -> ProviderTransfer: ...

    def find_transfer(self, reference: str) -> ProviderTransfer | None: ...
