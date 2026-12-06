from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter

from app.api.schemas.me import MeResponse, OnboardingChecklist, ProfileUpdateRequest, build_checklist
from app.api.schemas.salary import SalaryDateRequest, SalaryDateResponse
from app.core.deps import CurrentUser, DbSession, VerifiedUser
from app.core.errors import AppError
from app.db.models import User
from app.domain.salary import next_salary_date
from app.services import kyc_service, rule_service, salary_service, wallet_service

router = APIRouter(tags=["me"])


def _me(db, user: User) -> MeResponse:
    return MeResponse.from_user(user, kyc_service.status_of(db, user), salary_service.is_active(db, user),
                              wallet_service.has_wallet(db, user), rule_service.has_active_rule(db, user))


@router.get("/me", response_model=MeResponse)
def get_me(user: CurrentUser, db: DbSession) -> MeResponse:
    return _me(db, user)


@router.put("/me/profile", response_model=MeResponse)
@router.patch("/me/profile", response_model=MeResponse, include_in_schema=False)
def update_profile(body: ProfileUpdateRequest, user: VerifiedUser, db: DbSession) -> MeResponse:
    user.country = body.country
    user.phone = body.phone
    if "expected_salary_day" in body.model_fields_set:
        user.expected_salary_day = body.expected_salary_day
    db.commit()
    return _me(db, user)


@router.get("/me/onboarding", response_model=OnboardingChecklist)
def get_onboarding(user: CurrentUser, db: DbSession) -> OnboardingChecklist:
    return build_checklist(user, kyc_service.status_of(db, user), salary_service.is_active(db, user),
                              wallet_service.has_wallet(db, user), rule_service.has_active_rule(db, user))


def _salary_date(user: User) -> SalaryDateResponse:
    if user.expected_salary_day is None:
        raise AppError(404, "SALARY_DAY_NOT_SET", "Set your expected salary day first.")
    today = datetime.now(ZoneInfo(user.timezone)).date()
    return SalaryDateResponse(day=user.expected_salary_day, timezone=user.timezone,
                              next_date=next_salary_date(user.expected_salary_day, today))


@router.put("/me/salary-date", response_model=SalaryDateResponse)
def set_salary_date(body: SalaryDateRequest, user: VerifiedUser, db: DbSession) -> SalaryDateResponse:
    """Informational only: the expected date never triggers a split, a confirmed pay-in does."""
    user.expected_salary_day = body.day
    if body.timezone:
        user.timezone = body.timezone
    db.commit()
    return _salary_date(user)


@router.get("/me/salary-date/next", response_model=SalaryDateResponse)
def get_next_salary_date(user: CurrentUser) -> SalaryDateResponse:
    return _salary_date(user)
