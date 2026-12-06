import uuid
from datetime import date, datetime
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, EmailStr, Field, StringConstraints, field_validator

from app.api.schemas.money import MoneyResponse
from app.db.models import IncomingPayment, SalaryAccount
from app.domain.money import Money, normalize_currency, CurrencyError

Nin = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^\d{10,11}$")]


class SalaryAccountRequest(BaseModel):
    nin: Nin

    def __repr__(self) -> str:
        return "SalaryAccountRequest(nin='***')"

    __str__ = __repr__


class SalaryAccountResponse(BaseModel):
    id: uuid.UUID
    status: str
    provider: str
    bank_name: str | None
    account_number: str | None
    account_name: str | None
    currency: str
    balance: MoneyResponse
    failure_reason: str | None
    activated_at: datetime | None

    @classmethod
    def of(cls, account: SalaryAccount, balance: Money) -> "SalaryAccountResponse":
        return cls(id=account.id, status=account.status, provider=account.provider, bank_name=account.bank_name,
                   account_number=account.account_number, account_name=account.account_name,
                   currency=account.currency, balance=MoneyResponse.of(balance),
                   failure_reason=account.failure_reason, activated_at=account.activated_at)


class IncomingPaymentResponse(BaseModel):
    id: uuid.UUID
    amount: MoneyResponse
    status: str
    source: str
    provider: str
    provider_transaction_id: str
    payer_name: str | None
    narration: str | None
    confirmed_at: datetime

    @classmethod
    def of(cls, p: IncomingPayment) -> "IncomingPaymentResponse":
        return cls(id=p.id, amount=MoneyResponse.of(Money(p.amount, p.currency)), status=p.status, source=p.source,
                   provider=p.provider, provider_transaction_id=p.provider_transaction_id,
                   payer_name=p.payer_name, narration=p.narration, confirmed_at=p.confirmed_at)


class SalaryDateRequest(BaseModel):
    day: Annotated[int, Field(ge=1, le=31)]
    timezone: str | None = None

    @field_validator("timezone")
    @classmethod
    def _timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Unknown timezone, e.g. Africa/Lagos")
        return value


class SalaryDateResponse(BaseModel):
    day: int
    timezone: str
    next_date: date


class SimulatePayinRequest(BaseModel):
    email: EmailStr
    amount: Annotated[int, Field(gt=0, le=10_000_000_000, description="Minor units, e.g. 60000000 = ₦600,000.00")]
    currency: str = "NGN"
    transaction_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_\-]{1,40}$")] | None = Field(
        None, description="Reuse an id to replay the same pay-in")
    payer_name: Annotated[str, StringConstraints(max_length=200)] | None = None

    @field_validator("currency")
    @classmethod
    def _currency(cls, value: str) -> str:
        try:
            return normalize_currency(value)
        except CurrencyError as exc:
            raise ValueError(str(exc))


class SimulatePayinResponse(BaseModel):
    outcome: str
    payment: IncomingPaymentResponse | None
    salary_balance: MoneyResponse
    split_execution_id: uuid.UUID | None = None
    split_status: str | None = None
