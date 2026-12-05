from fastapi import APIRouter

from app.api.schemas.me import MeResponse, ProfileUpdateRequest
from app.core.deps import CurrentUser, DbSession, VerifiedUser

router = APIRouter(tags=["me"])


@router.get("/me", response_model=MeResponse)
def get_me(user: CurrentUser) -> MeResponse:
    return MeResponse.from_user(user)


@router.patch("/me/profile", response_model=MeResponse)
def update_profile(body: ProfileUpdateRequest, user: VerifiedUser, db: DbSession) -> MeResponse:
    user.country = body.country
    user.phone = body.phone
    db.commit()
    return MeResponse.from_user(user)
