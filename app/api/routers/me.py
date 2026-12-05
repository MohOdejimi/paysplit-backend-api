from fastapi import APIRouter

from app.api.schemas.me import MeResponse, OnboardingChecklist, ProfileUpdateRequest, build_checklist
from app.core.deps import CurrentUser, DbSession, VerifiedUser
from app.services import kyc_service

router = APIRouter(tags=["me"])


@router.get("/me", response_model=MeResponse)
def get_me(user: CurrentUser, db: DbSession) -> MeResponse:
    return MeResponse.from_user(user, kyc_service.status_of(db, user))


@router.put("/me/profile", response_model=MeResponse)
@router.patch("/me/profile", response_model=MeResponse, include_in_schema=False)
def update_profile(body: ProfileUpdateRequest, user: VerifiedUser, db: DbSession) -> MeResponse:
    user.country = body.country
    user.phone = body.phone
    if "expected_salary_day" in body.model_fields_set:
        user.expected_salary_day = body.expected_salary_day
    db.commit()
    return MeResponse.from_user(user, kyc_service.status_of(db, user))


@router.get("/me/onboarding", response_model=OnboardingChecklist)
def get_onboarding(user: CurrentUser, db: DbSession) -> OnboardingChecklist:
    return build_checklist(user, kyc_service.status_of(db, user))
