"""Smile ID helpers: webhook signature verification and result-status mapping.

Note: Smile ID's signature covers only the timestamp + partner ID, not the body,
so the app must re-fetch the job status from Smile ID before trusting a verdict.
"""

import base64
import hashlib
import hmac
from collections.abc import Iterable
from enum import StrEnum


class KycStatus(StrEnum):
    PENDING = "pending"
    VERIFIED = "verified"
    NEEDS_REVIEW = "needs_review"
    REJECTED = "rejected"
    FAILED = "failed"


SMILE_STATUS_MAP = {
    "clear": KycStatus.VERIFIED,
    "attention": KycStatus.NEEDS_REVIEW,
    "block": KycStatus.REJECTED,
    "error": KycStatus.FAILED,
}


def map_status(smile_status: str | None) -> KycStatus:
    return SMILE_STATUS_MAP.get((smile_status or "").lower(), KycStatus.PENDING)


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
