"""Flutterwave webhook helpers: verif-hash check and payload normalisation.

Flutterwave sends the secret hash configured on the dashboard in the `verif-hash`
header. It does not sign the body, so state changes must re-verify the
transaction/transfer with the Flutterwave API before trusting it.
"""

import hmac
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any


class FlwStatus(StrEnum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


_STATUS_MAP = {
    "successful": FlwStatus.SUCCEEDED,
    "success": FlwStatus.SUCCEEDED,
    "completed": FlwStatus.SUCCEEDED,
    "failed": FlwStatus.FAILED,
    "cancelled": FlwStatus.FAILED,
    "reversed": FlwStatus.FAILED,
}


@dataclass(frozen=True)
class FlutterwaveEvent:
    kind: str  # "transfer" | "charge" | other lower-cased event name
    event: str  # raw event name as sent
    provider_id: str | None
    reference: str | None
    status: FlwStatus
    raw_status: str | None
    amount_kobo: int | None
    currency: str | None
    message: str | None


def verify_webhook(header_value: str | None, secret_hash: str) -> bool:
    if not header_value or not secret_hash:
        return False
    return hmac.compare_digest(header_value.encode(), secret_hash.encode())


def to_kobo(amount: Any) -> int | None:
    if amount is None:
        return None
    return int((Decimal(str(amount)) * 100).to_integral_value())


def map_status(raw: str | None) -> FlwStatus:
    return _STATUS_MAP.get((raw or "").lower(), FlwStatus.PENDING)


def parse_webhook(payload: dict) -> FlutterwaveEvent:
    """Accept both observed shapes:
    - legacy: {"event.type": "Transfer", "transfer": {...}}
    - v3:     {"event": "transfer.completed", "data": {...}}
    """
    event = payload.get("event") or payload.get("event.type") or ""
    data = payload.get("data") or payload.get("transfer") or payload

    name = event.lower()
    if "transfer" in name or "transfer" in payload:
        kind = "transfer"
    elif "charge" in name or "bank_transfer_transaction" in name:
        kind = "charge"
    else:
        kind = name or "unknown"

    reference = data.get("reference") or data.get("tx_ref") or data.get("txRef")
    raw_status = data.get("status")
    provider_id = data.get("id")

    return FlutterwaveEvent(
        kind=kind,
        event=event,
        provider_id=str(provider_id) if provider_id is not None else None,
        reference=reference,
        status=map_status(raw_status),
        raw_status=raw_status,
        amount_kobo=to_kobo(data.get("amount")),
        currency=data.get("currency"),
        message=data.get("complete_message") or data.get("processor_response"),
    )
