from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, File, UploadFile

from app.api.routers.auth import _send
from app.api.schemas.kyc import (
    MAX_IMAGE_BYTES,
    KycIdentityRequest,
    KycLimitsResponse,
    KycLivenessRequest,
    KycStatusResponse,
    validate_jpeg,
)
from app.core.config import settings
from app.core.errors import AppError
from app.core.deps import Client, DbSession, Email, VerifiedUser, Verifier
from app.core.rate_limit import MINUTE, limiter
from app.db.models import KycStatus, KycVerification, User
from app.domain.kyc import mask_id
from app.services import kyc_service
from app.services.auth_service import Outbox

router = APIRouter(prefix="/kyc", tags=["kyc"])

_NEXT_ACTION = {
    KycStatus.NOT_STARTED: "submit_identity",
    KycStatus.IN_PROGRESS: "submit_liveness",
    KycStatus.PENDING_REVIEW: "wait",
    KycStatus.ACTION_REQUIRED: "submit_identity",
    KycStatus.REJECTED: "submit_identity",
    KycStatus.REVERIFICATION_REQUIRED: "submit_identity",
    KycStatus.APPROVED: None,
}


def _status(db, user: User, v: KycVerification | None) -> KycStatusResponse:
    status = v.status if v else KycStatus.NOT_STARTED
    remaining = max(settings.kyc_max_attempts - kyc_service.attempts_used(db, user), 0)
    next_action = _NEXT_ACTION.get(status)
    if next_action == "submit_identity" and remaining == 0:
        next_action = "contact_support"
    limits = kyc_service.limits(status)
    return KycStatusResponse(
        status=status,
        next_action=next_action,
        provider=v.provider if v else None,
        id_type=v.id_type if v else None,
        id_number_masked=mask_id(v.id_last4) if v else None,
        reason=v.reason if v else None,
        submitted_at=v.submitted_at if v else None,
        decided_at=v.decided_at if v else None,
        attempts_remaining=remaining,
        limits=KycLimitsResponse(tier=limits.tier, per_transfer_limit_kobo=limits.per_transfer_limit_kobo,
                                 daily_limit_kobo=limits.daily_limit_kobo),
    )


@router.post("/identity", response_model=KycStatusResponse)
def submit_identity(body: KycIdentityRequest, user: VerifiedUser, db: DbSession, client: Client,
                    verifier: Verifier) -> KycStatusResponse:
    limiter.hit(f"kyc-identity:user:{user.id}", 10, 60 * MINUTE)
    data = kyc_service.IdentityInput(body.id_type, body.id_number, body.first_name, body.last_name,
                                     body.date_of_birth)
    verification = kyc_service.submit_identity(db, user, verifier, data, client)
    return _status(db, user, verification)


@router.post("/liveness", response_model=KycStatusResponse, status_code=202)
def submit_liveness(body: KycLivenessRequest, user: VerifiedUser, db: DbSession, client: Client,
                    verifier: Verifier) -> KycStatusResponse:
    limiter.hit(f"kyc-liveness:user:{user.id}", 5, 60 * MINUTE)
    selfie, frames = body.decoded()
    verification = kyc_service.submit_liveness(db, user, verifier, selfie, frames, client)
    return _status(db, user, verification)


Image = Annotated[UploadFile, File(description="JPEG, max 2 MB")]
OptionalImage = Annotated[UploadFile, File(description="JPEG, max 2 MB (optional)")]


async def _read_jpeg(field: str, upload: UploadFile) -> bytes:
    try:
        return validate_jpeg(await upload.read(MAX_IMAGE_BYTES + 1))
    except ValueError as exc:
        raise AppError(422, "VALIDATION_ERROR", "Request validation failed",
                       [{"field": field, "message": str(exc)}])


@router.post("/liveness/upload", response_model=KycStatusResponse, status_code=202)
async def upload_liveness(
    user: VerifiedUser,
    db: DbSession,
    client: Client,
    verifier: Verifier,
    selfie_image: Image,
    liveness_image_1: Image,
    liveness_image_2: OptionalImage = None,
    liveness_image_3: OptionalImage = None,
    liveness_image_4: OptionalImage = None,
    liveness_image_5: OptionalImage = None,
    liveness_image_6: OptionalImage = None,
) -> KycStatusResponse:
    """Same as POST /kyc/liveness, with the images as file uploads instead of base64."""
    limiter.hit(f"kyc-liveness:user:{user.id}", 5, 60 * MINUTE)
    selfie = await _read_jpeg("selfie_image", selfie_image)
    uploads = [liveness_image_1, liveness_image_2, liveness_image_3, liveness_image_4, liveness_image_5,
               liveness_image_6]
    frames = [await _read_jpeg(f"liveness_image_{i}", f) for i, f in enumerate(uploads, 1) if f and f.filename]
    verification = kyc_service.submit_liveness(db, user, verifier, selfie, frames, client)
    return _status(db, user, verification)


@router.get("/status", response_model=KycStatusResponse)
def get_status(user: VerifiedUser, db: DbSession, verifier: Verifier, email: Email,
               background: BackgroundTasks) -> KycStatusResponse:
    outbox: Outbox = []
    verification = kyc_service.refresh(db, user, verifier, outbox)
    _send(background, email, outbox)
    return _status(db, user, verification)
