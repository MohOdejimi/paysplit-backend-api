import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.api.schemas.beneficiaries import mask
from app.api.schemas.money import MoneyResponse
from app.db.models import ReconciliationIssue, Transfer, TransferAttempt
from app.domain.money import Money


class TransferAttemptResponse(BaseModel):
    action: str
    outcome: str
    provider_status: str | None
    error: str | None
    retryable: bool | None
    created_at: datetime

    @classmethod
    def of(cls, a: TransferAttempt) -> "TransferAttemptResponse":
        return cls(action=a.action, outcome=a.outcome, provider_status=a.provider_status, error=a.error,
                   retryable=a.retryable, created_at=a.created_at)


class TransferResponse(BaseModel):
    id: uuid.UUID
    reference: str
    status: str
    amount: MoneyResponse
    beneficiary_id: uuid.UUID
    account_name: str
    account_number_masked: str
    bank_code: str
    narration: str | None
    split_execution_id: uuid.UUID | None
    provider: str | None
    provider_transfer_id: str | None
    provider_status: str | None
    attempts: int
    next_attempt_at: datetime | None
    last_error: str | None
    created_at: datetime
    completed_at: datetime | None

    @classmethod
    def fields_of(cls, t: Transfer) -> dict:
        return dict(id=t.id, reference=t.reference, status=t.status, amount=MoneyResponse.of(Money(t.amount, t.currency)),
                    beneficiary_id=t.beneficiary_id, account_name=t.account_name,
                    account_number_masked=mask(t.account_number), bank_code=t.bank_code, narration=t.narration,
                    split_execution_id=t.item.execution_id if t.item else None, provider=t.provider,
                    provider_transfer_id=t.provider_transfer_id, provider_status=t.provider_status,
                    attempts=t.attempts, next_attempt_at=t.next_attempt_at, last_error=t.last_error,
                    created_at=t.created_at, completed_at=t.completed_at)

    @classmethod
    def of(cls, t: Transfer) -> "TransferResponse":
        return cls(**cls.fields_of(t))


class TransferDetailResponse(TransferResponse):
    attempt_log: list[TransferAttemptResponse]

    @classmethod
    def of(cls, t: Transfer) -> "TransferDetailResponse":
        return cls(**cls.fields_of(t), attempt_log=[TransferAttemptResponse.of(a) for a in t.attempt_log])


class SimulateTransferRequest(BaseModel):
    outcome: Literal["success", "failed", "reversed"]


class SimulateTransferResponse(BaseModel):
    changed: bool
    transfer: TransferDetailResponse


class ReconciliationIssueResponse(BaseModel):
    id: uuid.UUID
    kind: str
    subject_type: str
    subject_id: uuid.UUID
    user_id: uuid.UUID | None
    local_status: str | None
    provider_status: str | None
    detail: str | None
    occurrences: int
    created_at: datetime
    last_seen_at: datetime
    resolved_at: datetime | None
    resolution_note: str | None

    @classmethod
    def of(cls, i: ReconciliationIssue) -> "ReconciliationIssueResponse":
        return cls(id=i.id, kind=i.kind, subject_type=i.subject_type, subject_id=i.subject_id, user_id=i.user_id,
                   local_status=i.local_status, provider_status=i.provider_status, detail=i.detail,
                   occurrences=i.occurrences, created_at=i.created_at, last_seen_at=i.last_seen_at,
                   resolved_at=i.resolved_at, resolution_note=i.resolution_note)


class ResolveIssueRequest(BaseModel):
    note: str = Field(min_length=3, max_length=255)


class JobReport(BaseModel):
    counts: dict[str, int]
