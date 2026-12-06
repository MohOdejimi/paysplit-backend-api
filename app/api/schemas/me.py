import re
import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator

from app.db.models import KycStatus, User

_NG_MOBILE = re.compile(r"^(?:\+?234|0)([789][01]\d{8})$")


def normalize_ng_phone(raw: str) -> str:
    match = _NG_MOBILE.match(re.sub(r"[\s\-()]", "", raw))
    if not match:
        raise ValueError("Enter a valid Nigerian mobile number, e.g. 08031234567 or +2348031234567")
    return "+234" + match.group(1)


class OnboardingStep(BaseModel):
    key: str
    label: str
    complete: bool
    status: str | None = None


class OnboardingChecklist(BaseModel):
    complete: bool
    next_step: str | None
    kyc_status: str
    steps: list[OnboardingStep]


def build_checklist(user: User, kyc_status: str, salary_account_active: bool = False,
                    has_wallet: bool = False, has_rule: bool = False) -> OnboardingChecklist:
    steps = [
        OnboardingStep(key="verify_email", label="Verify your email", complete=user.email_verified),
        OnboardingStep(key="complete_profile", label="Add your country and phone number",
                       complete=user.profile_complete),
        OnboardingStep(key="verify_identity", label="Verify your identity", complete=kyc_status == KycStatus.APPROVED,
                       status=kyc_status),
        OnboardingStep(key="set_salary_day", label="Set your expected salary day",
                       complete=user.expected_salary_day is not None),
        OnboardingStep(key="create_salary_account", label="Get your salary account",
                       complete=salary_account_active),
        OnboardingStep(key="create_wallet", label="Create your first wallet", complete=has_wallet),
        OnboardingStep(key="create_split_rule", label="Create your first split rule",
                       complete=has_rule),
    ]
    next_step = next((s.key for s in steps if not s.complete), None)
    return OnboardingChecklist(complete=next_step is None, next_step=next_step, kyc_status=kyc_status, steps=steps)


class OnboardingStatus(BaseModel):
    email_verified: bool
    profile_complete: bool
    kyc_status: str
    next_step: str | None


class MeResponse(BaseModel):
    id: uuid.UUID
    first_name: str
    last_name: str
    email: str
    email_verified: bool
    role: str
    status: str
    country: str | None
    phone: str | None
    expected_salary_day: int | None
    timezone: str
    created_at: datetime
    onboarding: OnboardingStatus

    @classmethod
    def from_user(cls, user: User, kyc_status: str = KycStatus.NOT_STARTED,
                  salary_account_active: bool = False, has_wallet: bool = False,
                  has_rule: bool = False) -> "MeResponse":
        checklist = build_checklist(user, kyc_status, salary_account_active, has_wallet, has_rule)
        return cls(
            id=user.id,
            first_name=user.first_name,
            last_name=user.last_name,
            email=user.email,
            email_verified=user.email_verified,
            role=user.role,
            status=user.status,
            country=user.country,
            phone=user.phone,
            expected_salary_day=user.expected_salary_day,
            timezone=user.timezone,
            created_at=user.created_at,
            onboarding=OnboardingStatus(
                email_verified=user.email_verified,
                profile_complete=user.profile_complete,
                kyc_status=kyc_status,
                next_step=checklist.next_step,
            ),
        )


class ProfileUpdateRequest(BaseModel):
    country: Literal["NG"]
    phone: str
    expected_salary_day: Annotated[int, Field(ge=1, le=31)] | None = None

    @field_validator("phone")
    @classmethod
    def _phone(cls, value: str) -> str:
        return normalize_ng_phone(value)
