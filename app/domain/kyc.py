import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum


class KycStatus(StrEnum):
    NOT_STARTED = "not_started"
    IN_PROGRESS = "in_progress"
    PENDING_REVIEW = "pending_review"
    ACTION_REQUIRED = "action_required"
    APPROVED = "approved"
    REJECTED = "rejected"
    REVERIFICATION_REQUIRED = "reverification_required"


class KycIdType(StrEnum):
    NIN = "NIN"
    BVN = "BVN"


ID_NUMBER_LENGTHS = {KycIdType.NIN: (10, 11), KycIdType.BVN: (11,)}


@dataclass(frozen=True)
class KycLimits:
    tier: int
    per_transfer_limit_kobo: int
    daily_limit_kobo: int


def limits_for(status: str, per_transfer_kobo: int, daily_kobo: int) -> KycLimits:
    if status == KycStatus.APPROVED:
        return KycLimits(1, per_transfer_kobo, daily_kobo)
    return KycLimits(0, 0, 0)


def mask_id(last4: str) -> str:
    return "*******" + last4


def _name_tokens(name: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z\s]", " ", folded.replace("'", "")).split()


def names_match(account_first: str, account_last: str, id_first: str, id_last: str) -> bool:
    """Account first name must be one of the ID's given names, and last names must be equal."""
    first = _name_tokens(account_first)
    return (
        bool(first)
        and _name_tokens(account_last) == _name_tokens(id_last)
        and all(token in _name_tokens(id_first) for token in first)
    )
