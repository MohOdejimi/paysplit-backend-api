import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, StringConstraints, field_validator

from app.api.schemas.rules import SplitRuleBrief
from app.db.models import Beneficiary, BeneficiaryCategory

AccountNumber = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^\d{10}$")]
BankCode = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9]{2,20}$")]
Nickname = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]


def mask(account_number: str) -> str:
    return "*" * (len(account_number) - 4) + account_number[-4:]


class BankResponse(BaseModel):
    code: str
    name: str


class ResolveRequest(BaseModel):
    bank_code: BankCode
    account_number: AccountNumber


class ResolveResponse(BaseModel):
    bank_code: str
    bank_name: str
    account_number: str
    account_name: str
    name_verified: bool


class BeneficiaryCreateRequest(ResolveRequest):
    nickname: Nickname | None = None
    category: BeneficiaryCategory = BeneficiaryCategory.OTHER


class BeneficiaryUpdateRequest(BaseModel):
    nickname: Nickname | None = None
    category: BeneficiaryCategory | None = None
    bank_code: BankCode | None = None
    account_number: AccountNumber | None = None

    @field_validator("category", "bank_code", "account_number")
    @classmethod
    def _not_null(cls, value):
        if value is None:
            raise ValueError("Cannot be null")
        return value


class BeneficiaryResponse(BaseModel):
    id: uuid.UUID
    nickname: str | None
    account_name: str
    category: str
    bank_code: str
    bank_name: str
    account_number_masked: str
    currency: str
    name_verified: bool
    created_at: datetime

    @classmethod
    def of(cls, b: Beneficiary, **extra) -> "BeneficiaryResponse":
        return cls(id=b.id, nickname=b.nickname, account_name=b.account_name, category=b.category,
                   bank_code=b.bank_code, bank_name=b.bank_name, account_number_masked=mask(b.account_number),
                   currency=b.currency, name_verified=b.name_verified, created_at=b.created_at, **extra)


class BeneficiaryDetailResponse(BeneficiaryResponse):
    linked_rule: SplitRuleBrief | None = None
    transfers: list[dict] = []  # Phase 8
