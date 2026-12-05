import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, StringConstraints

from app.db.models import User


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
    created_at: datetime
    onboarding: OnboardingStatus

    @classmethod
    def from_user(cls, user: User) -> "MeResponse":
        profile_complete = bool(user.country and user.phone)
        if not user.email_verified:
            next_step = "verify_email"
        elif not profile_complete:
            next_step = "complete_profile"
        else:
            next_step = "verify_identity"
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
            created_at=user.created_at,
            onboarding=OnboardingStatus(
                email_verified=user.email_verified,
                profile_complete=profile_complete,
                kyc_status="not_started",
                next_step=next_step,
            ),
        )


class ProfileUpdateRequest(BaseModel):
    country: Literal["NG"]
    phone: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^\+?[0-9]{10,15}$")]
