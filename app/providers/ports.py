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
