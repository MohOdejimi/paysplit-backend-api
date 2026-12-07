import base64
import hashlib
import hmac
import logging
from collections.abc import Iterable
from datetime import UTC, datetime

import usesmileid
from usesmileid.errors import AuthenticationError, InvalidRequestError, PermissionError, SmileIDError

from app.domain.kyc import KycIdType, KycStatus
from app.providers.ports import KycJob, KycResult, KycSubmission, VerificationError

logger = logging.getLogger("paysplit.smileid")

SMILE_STATUS_MAP = {
    "clear": KycStatus.APPROVED,
    "attention": KycStatus.PENDING_REVIEW,
    "block": KycStatus.REJECTED,
    "error": KycStatus.ACTION_REQUIRED,
}

# NIN goes through Smile ID's NATIONAL_ID authority. BVN needs BVN_MFA (an OTP session), not wired up yet.
SMILE_ID_TYPES = {("NG", KycIdType.NIN): "NATIONAL_ID"}

# The sandbox only accepts its documented test identities, matched on given names + last name + email.
SANDBOX_TEST_EMAILS = {
    ("amina fatou", "clearwater"): "amina.clearwater@example.com",
    ("thandiwe nomsa", "fewflags"): "thandiwe.fewflags@example.com",
    ("fatima bello", "ghostwell"): "fatima.ghostwell@example.com",
    ("ngozi ifeoma", "downsworth"): "ngozi.downsworth@example.com",
}


def map_status(smile_status: str | None) -> KycStatus:
    return SMILE_STATUS_MAP.get((smile_status or "").lower(), KycStatus.PENDING_REVIEW)


def compute_signature(timestamp: str, partner_id: str, api_key: str) -> str:
    message = f"{timestamp}{partner_id}sid_request".encode()
    digest = hmac.new(api_key.encode(), message, hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


def verify_signature(
    signature: str | None,
    timestamp: str | None,
    partner_id: str,
    api_keys: Iterable[str],
) -> bool:
    if not signature or not timestamp:
        return False
    return any(
        hmac.compare_digest(compute_signature(timestamp, partner_id, key), signature)
        for key in api_keys
        if key
    )


def timestamp_is_fresh(timestamp: str | None, tolerance_seconds: int, now: datetime | None = None) -> bool:
    try:
        sent = datetime.fromisoformat(timestamp or "")
    except ValueError:
        return False
    if sent.tzinfo is None:
        sent = sent.replace(tzinfo=UTC)
    return abs(((now or datetime.now(UTC)) - sent).total_seconds()) <= tolerance_seconds


class SmileIdVerificationProvider:
    name = "smileid"

    def __init__(self, partner_id: str, api_key: str, environment: str, callback_url: str | None,
                 privacy_policy_url: str, client: usesmileid.Client | None = None) -> None:
        self._environment = environment
        self._callback_url = callback_url or None
        self._privacy_policy_url = privacy_policy_url
        self._client = client or usesmileid.Client(
            partner_id=partner_id, api_key=api_key, environment=environment,
            default_callback_url=self._callback_url, timeout=30,
        )

    def supports(self, country: str, id_type: str) -> bool:
        return (country, id_type) in SMILE_ID_TYPES

    def _email_for(self, s: KycSubmission) -> str:
        if self._environment == "sandbox":
            return SANDBOX_TEST_EMAILS.get((s.first_name.lower(), s.last_name.lower()), s.email)
        return s.email

    def submit_biometric_kyc(self, s: KycSubmission) -> KycJob:
        user_details = {
            "given_names": s.first_name,
            "last_name": s.last_name,
            "dob": s.date_of_birth.isoformat(),
            "email": self._email_for(s),
        }
        if s.phone:
            user_details["phone_number"] = s.phone
        consent = usesmileid.Consent.granted(
            granted_at=s.consent_at, notice_language="EN", notice_privacy_policy_url=self._privacy_policy_url
        )
        try:
            accepted = self._client.biometric_kyc.verify(
                consent=consent,
                country=s.country,
                id_type=SMILE_ID_TYPES[(s.country, s.id_type)],
                id_number=s.id_number,
                user_details=user_details,
                selfie_image=s.selfie_image,
                liveness_images=s.liveness_images,
                callback_url=self._callback_url,
                partner_params={"reference": s.reference},
            )
        except (InvalidRequestError, AuthenticationError, PermissionError) as exc:
            logger.warning("Smile ID rejected job ref=%s: %s status=%s code=%s smile_request_id=%s body=%s",
                           s.reference, type(exc).__name__, exc.status_code, exc.code, exc.request_id,
                           (exc.raw_body or "")[:500])
            retryable = not isinstance(exc, InvalidRequestError)
            raise VerificationError(str(exc), retryable=retryable) from exc
        except SmileIDError as exc:
            logger.warning("Smile ID unavailable for ref=%s: %s", s.reference, type(exc).__name__)
            raise VerificationError(str(exc), retryable=True) from exc
        if not accepted.job_id:
            raise VerificationError("Smile ID did not return a job id", retryable=True)
        return KycJob(job_id=accepted.job_id, provider_user_id=accepted.user_id)

    def get_result(self, job_id: str) -> KycResult:
        try:
            job = self._client.verifications.retrieve(job_id)
        except SmileIDError as exc:
            raise VerificationError(str(exc), retryable=True) from exc
        raw = (job.status or "").lower()
        if not job.is_complete:
            return KycResult(job_id, complete=False, status=KycStatus.PENDING_REVIEW, provider_result=None)
        return KycResult(job_id, complete=True, status=map_status(raw), provider_result=raw)
