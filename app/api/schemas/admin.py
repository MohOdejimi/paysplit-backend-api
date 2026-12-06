import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

from app.api.schemas.beneficiaries import BeneficiaryResponse
from app.api.schemas.rules import SplitRuleResponse
from app.api.schemas.salary import IncomingPaymentResponse, SalaryAccountResponse
from app.api.schemas.splits import SplitDetailResponse, SplitResponse
from app.api.schemas.wallets import WalletResponse
from app.db.models import KycVerification, User
from app.services.admin_service import Eligibility

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class OverviewResponse(BaseModel):
    total_users: int
    verified_users: int
    unverified_users: int
    email_verified_users: int
    users_by_kyc_status: dict[str, int]
    active_salary_accounts: int
    confirmed_payins: int
    total_confirmed_salary: dict[str, int] = Field(description="Minor units per currency")
    split_executions: int


class AdminUserSummary(BaseModel):
    id: uuid.UUID
    email: str
    first_name: str
    last_name: str
    status: str
    email_verified: bool
    kyc_status: str
    salary_account_status: str | None
    payin_eligible: bool
    payin_ineligible_reason: str | None
    created_at: datetime

    @classmethod
    def of(cls, user: User, kyc_status: str, account_status: str | None, e: Eligibility) -> "AdminUserSummary":
        return cls(id=user.id, email=user.email, first_name=user.first_name, last_name=user.last_name,
                   status=user.status, email_verified=user.email_verified, kyc_status=kyc_status,
                   salary_account_status=account_status, payin_eligible=e.eligible,
                   payin_ineligible_reason=e.reason, created_at=user.created_at)


class AdminKyc(BaseModel):
    status: str
    provider: str
    id_type: str
    id_last4: str
    reason: str | None
    attempts: int
    submitted_at: datetime | None
    decided_at: datetime | None

    @classmethod
    def of(cls, v: KycVerification) -> "AdminKyc":
        return cls(status=v.status, provider=v.provider, id_type=v.id_type, id_last4=v.id_last4, reason=v.reason,
                   attempts=v.attempts, submitted_at=v.submitted_at, decided_at=v.decided_at)


class AdminUserDetail(AdminUserSummary):
    phone: str | None
    country: str | None
    timezone: str
    expected_salary_day: int | None
    kyc: AdminKyc | None
    salary_account: SalaryAccountResponse | None
    wallets: list[WalletResponse]
    beneficiaries: list[BeneficiaryResponse]
    rules: list[SplitRuleResponse]
    recent_splits: list[SplitResponse]


class AdminProfileUpdate(BaseModel):
    first_name: Name | None = None
    last_name: Name | None = None


class AdminPayinRequest(BaseModel):
    user_id: uuid.UUID
    amount: Annotated[int, Field(gt=0, le=10_000_000_000, description="Minor units, e.g. 60000000 = ₦600,000.00")]
    payer_name: Annotated[str, StringConstraints(max_length=200)] | None = None


class AdminPayinResponse(BaseModel):
    outcome: str
    payment: IncomingPaymentResponse | None
    split: SplitDetailResponse | None
