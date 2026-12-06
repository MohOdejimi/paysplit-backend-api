import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints, field_validator

from app.api.schemas.money import MoneyResponse
from app.api.schemas.rules import SplitRuleBrief
from app.db.models import Wallet, WalletCategory
from app.domain.money import CurrencyError, Money, normalize_currency
from app.services.wallet_service import Activity, WalletStats

WalletName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
Amount = Annotated[int, Field(gt=0, le=10_000_000_000, description="Minor units (kobo for NGN)")]
IdempotencyKey = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_\-]{8,64}$")]


class WalletCreateRequest(BaseModel):
    name: WalletName
    category: WalletCategory = WalletCategory.SAVINGS
    currency: str = "NGN"
    target_amount: Amount | None = None

    @field_validator("currency")
    @classmethod
    def _currency(cls, value: str) -> str:
        try:
            value = normalize_currency(value)
        except CurrencyError as exc:
            raise ValueError(str(exc))
        if value != "NGN":
            raise ValueError("Only NGN wallets are supported for now")
        return value


class WalletUpdateRequest(BaseModel):
    name: WalletName | None = None
    category: WalletCategory | None = None
    target_amount: Amount | None = Field(None, description="Send null to clear the target")

    @field_validator("name", "category")
    @classmethod
    def _not_null(cls, value):
        if value is None:
            raise ValueError("Cannot be null")
        return value


class WalletResponse(BaseModel):
    id: uuid.UUID
    name: str
    category: str
    currency: str
    balance: MoneyResponse
    target: MoneyResponse | None
    progress_percent: float | None
    created_at: datetime

    @classmethod
    def build(cls, wallet: Wallet, balance: Money, **extra) -> "WalletResponse":
        target = Money(wallet.target_amount, wallet.currency) if wallet.target_amount else None
        progress = round(min(100.0, balance.amount * 100 / target.amount), 1) if target else None
        return cls(id=wallet.id, name=wallet.name, category=wallet.category, currency=wallet.currency,
                   balance=MoneyResponse.of(balance), target=MoneyResponse.of(target) if target else None,
                   progress_percent=progress, created_at=wallet.created_at, **extra)


class ActivityResponse(BaseModel):
    entry_id: uuid.UUID
    type: str
    amount: MoneyResponse
    description: str | None
    created_at: datetime

    @classmethod
    def of(cls, a: Activity) -> "ActivityResponse":
        return cls(entry_id=a.entry_id, type=a.type, amount=MoneyResponse.of(a.amount), description=a.description,
                   created_at=a.created_at)


class WalletDetailResponse(WalletResponse):
    total_allocated: MoneyResponse
    total_moved_back: MoneyResponse
    linked_rule: SplitRuleBrief | None = None
    recent_activity: list[ActivityResponse]

    @classmethod
    def detail(cls, wallet: Wallet, stats: WalletStats, activity: list[Activity],
               rule=None) -> "WalletDetailResponse":
        return cls.build(wallet, stats.balance, linked_rule=SplitRuleBrief.of(rule), total_allocated=MoneyResponse.of(stats.total_allocated),
                         total_moved_back=MoneyResponse.of(stats.total_moved_back),
                         recent_activity=[ActivityResponse.of(a) for a in activity])


class MoveToSalaryRequest(BaseModel):
    amount: Amount
    idempotency_key: IdempotencyKey


class MoveToSalaryResponse(BaseModel):
    entry_id: uuid.UUID
    wallet_balance: MoneyResponse
    salary_balance: MoneyResponse
