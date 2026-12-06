import logging
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import ClientInfo
from app.core.errors import AppError
from app.core.security import decrypt_pii, encrypt_pii, hash_identifier
from app.db.base import utcnow
from app.db.models import KycStatus, KycVerification, User, WebhookEvent
from app.domain.kyc import KycLimits, limits_for, names_match
from app.providers.ports import KycResult, KycSubmission, VerificationError, VerificationProvider
from app.providers.verification import VerificationRouter
from app.services import notification_service as notify
from app.services.auth_service import Outbox, audit

logger = logging.getLogger("paysplit.kyc")

# Provider has given a verdict; only an admin or a new attempt changes it.
DECIDED = {KycStatus.APPROVED, KycStatus.REJECTED}
RESUBMITTABLE = {KycStatus.ACTION_REQUIRED, KycStatus.REJECTED, KycStatus.REVERIFICATION_REQUIRED}


@dataclass(frozen=True)
class IdentityInput:
    id_type: str
    id_number: str
    first_name: str
    last_name: str
    date_of_birth: date


def current(db: Session, user: User) -> KycVerification | None:
    return db.scalar(
        select(KycVerification)
        .where(KycVerification.user_id == user.id)
        .order_by(KycVerification.created_at.desc())
        .limit(1)
    )


def status_of(db: Session, user: User) -> str:
    verification = current(db, user)
    return verification.status if verification else KycStatus.NOT_STARTED


def limits(status: str) -> KycLimits:
    return limits_for(status, settings.kyc_tier1_per_transfer_limit_kobo, settings.kyc_tier1_daily_limit_kobo)


def attempts_used(db: Session, user: User) -> int:
    return db.scalar(
        select(func.count()).select_from(KycVerification).where(
            KycVerification.user_id == user.id, KycVerification.submitted_at.is_not(None)
        )
    ) or 0


def submit_identity(
    db: Session, user: User, router: VerificationRouter, data: IdentityInput, client: ClientInfo
) -> KycVerification:
    if not user.profile_complete:
        raise AppError(409, "PROFILE_INCOMPLETE", "Complete your profile before verifying your identity.")
    verification = current(db, user)
    if verification and verification.status == KycStatus.APPROVED:
        raise AppError(409, "KYC_ALREADY_APPROVED", "Your identity is already verified.")
    if verification and verification.status == KycStatus.PENDING_REVIEW:
        raise AppError(409, "KYC_IN_REVIEW", "Your verification is being reviewed.")

    if not names_match(user.first_name, user.last_name, data.first_name, data.last_name):
        raise AppError(422, "KYC_NAME_MISMATCH",
                       "The name on your ID must match your PaySplit account name. Contact support to change it.")

    provider = router.for_country(user.country)
    if not provider.supports(user.country, data.id_type):
        raise AppError(422, "ID_TYPE_UNAVAILABLE", f"{data.id_type} verification is not available yet. Use NIN.")
    if attempts_used(db, user) >= settings.kyc_max_attempts:
        raise AppError(403, "KYC_ATTEMPTS_EXCEEDED", "Too many verification attempts. Contact support.")

    id_hash = hash_identifier(data.id_type, data.id_number)
    taken = db.scalar(
        select(KycVerification.id).where(
            KycVerification.id_number_hash == id_hash,
            KycVerification.user_id != user.id,
            KycVerification.status == KycStatus.APPROVED,
        ).limit(1)
    )
    if taken:
        raise AppError(409, "IDENTITY_IN_USE", "This ID is linked to another PaySplit account. Contact support.")

    if verification is None or verification.status != KycStatus.IN_PROGRESS:
        verification = KycVerification(user_id=user.id, provider=provider.name, attempts=0)
        db.add(verification)
    verification.provider = provider.name
    verification.country = user.country
    verification.id_type = data.id_type
    verification.id_last4 = data.id_number[-4:]
    verification.id_number_hash = id_hash
    verification.id_number_encrypted = encrypt_pii(data.id_number)
    verification.first_name = data.first_name
    verification.last_name = data.last_name
    verification.date_of_birth = data.date_of_birth
    verification.status = KycStatus.IN_PROGRESS
    verification.reason = None
    verification.consent_at = utcnow()
    audit(db, "kyc.identity_submitted", client, user.id, id_type=data.id_type, provider=provider.name)
    db.commit()
    return verification


def submit_liveness(
    db: Session,
    user: User,
    router: VerificationRouter,
    selfie: bytes,
    liveness_images: list[bytes],
    client: ClientInfo,
) -> KycVerification:
    verification = current(db, user)
    if verification is None or verification.status != KycStatus.IN_PROGRESS or not verification.id_number_encrypted:
        raise AppError(409, "KYC_IDENTITY_REQUIRED", "Submit your ID details before the selfie check.")
    provider = router.for_country(verification.country)
    submission = KycSubmission(
        reference=str(verification.id),
        country=verification.country,
        id_type=verification.id_type,
        id_number=decrypt_pii(verification.id_number_encrypted),
        first_name=verification.first_name,
        last_name=verification.last_name,
        date_of_birth=verification.date_of_birth,
        email=user.email,
        phone=user.phone,
        selfie_image=selfie,
        liveness_images=liveness_images,
        consent_at=verification.consent_at,
    )
    try:
        job = provider.submit_biometric_kyc(submission)
    except VerificationError as exc:
        if exc.retryable:
            raise AppError(503, "KYC_PROVIDER_UNAVAILABLE", "Identity verification is unavailable. Try again shortly.")
        verification.status = KycStatus.ACTION_REQUIRED
        verification.reason = "submission_rejected"
        verification.id_number_encrypted = None
        audit(db, "kyc.submission_rejected", client, user.id, provider=provider.name)
        db.commit()
        raise AppError(422, "KYC_SUBMISSION_REJECTED", "Your details were rejected by the verification provider. "
                       "Check them and submit your ID details again.")

    now = utcnow()
    verification.provider_job_id = job.job_id
    verification.provider_user_id = job.provider_user_id
    verification.status = KycStatus.PENDING_REVIEW
    verification.submitted_at = now
    verification.attempts += 1
    verification.id_number_encrypted = None
    audit(db, "kyc.liveness_submitted", client, user.id, provider=provider.name, job_id=job.job_id)
    db.commit()
    return verification


def apply_result(
    db: Session, verification: KycVerification, result: KycResult, outbox: Outbox, source: str
) -> bool:
    if not result.complete or verification.provider_result is not None or verification.status in DECIDED:
        return False
    user = db.get(User, verification.user_id)
    verification.status = result.status
    verification.provider_result = result.provider_result
    verification.reason = (result.reason or "")[:64] or None
    verification.decided_at = utcnow()
    audit(db, "kyc.result", None, verification.user_id, provider=verification.provider,
          job_id=verification.provider_job_id, result=result.provider_result, status=result.status, source=source)
    message = notify.kyc_result(user, result.status, settings.kyc_max_attempts - attempts_used(db, user))
    notify.record(db, user, "kyc_result", f"kyc_result:{verification.id}", message, direct=True, status=result.status)
    outbox.append(message)
    return True


def refresh(db: Session, user: User, router: VerificationRouter, outbox: Outbox) -> KycVerification | None:
    """Polls the provider for an undecided job, as a fallback for a missed webhook."""
    verification = current(db, user)
    if (
        verification is None
        or verification.status != KycStatus.PENDING_REVIEW
        or verification.provider_result is not None
        or not verification.provider_job_id
    ):
        return verification
    now = utcnow()
    if verification.last_polled_at and now - verification.last_polled_at < timedelta(
        seconds=settings.kyc_poll_interval_seconds
    ):
        return verification
    provider = router.for_country(verification.country)
    verification.last_polled_at = now
    try:
        result = provider.get_result(verification.provider_job_id)
    except VerificationError:
        logger.warning("KYC poll failed for job=%s", verification.provider_job_id)
        db.commit()
        return verification
    apply_result(db, verification, result, outbox, source="poll")
    db.commit()
    return verification


def handle_webhook(db: Session, provider: VerificationProvider, payload: dict, outbox: Outbox) -> str:
    partner_params = payload.get("partner_params") or {}
    job_id = partner_params.get("job_id") or payload.get("job_id")
    if not job_id:
        return "ignored"
    verification = db.scalar(
        select(KycVerification).where(
            KycVerification.provider == provider.name, KycVerification.provider_job_id == str(job_id)
        )
    )
    if verification is None:
        logger.warning("%s webhook for unknown job=%s", provider.name, job_id)
        return "unknown_job"

    db.add(WebhookEvent(provider=provider.name, event_key=str(job_id), event_type="kyc.result"))
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return "duplicate"

    try:
        result = provider.get_result(str(job_id))
    except VerificationError:
        db.rollback()
        raise AppError(503, "KYC_PROVIDER_UNAVAILABLE", "Could not confirm the result with the provider.")
    if not result.complete:
        db.rollback()
        raise AppError(503, "KYC_RESULT_NOT_READY", "The provider has not finished this job yet.")

    reported = str(payload.get("status") or "").lower()
    if reported == result.provider_result and payload.get("reason"):
        result = KycResult(result.job_id, result.complete, result.status, result.provider_result,
                           str(payload["reason"]))
    elif reported and reported != result.provider_result:
        logger.warning("%s webhook status %s disagrees with job status %s for job=%s",
                       provider.name, reported, result.provider_result, job_id)
    apply_result(db, verification, result, outbox, source="webhook")
    db.commit()
    return "processed"
