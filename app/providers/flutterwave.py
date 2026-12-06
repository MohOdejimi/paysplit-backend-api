"""Flutterwave webhook helpers: verif-hash check and payload normalisation.

Flutterwave sends the secret hash configured on the dashboard in the `verif-hash`
header. It does not sign the body, so state changes must re-verify the
transaction/transfer with the Flutterwave API before trusting it.
"""

import hmac
import logging
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any

import httpx

from app.domain.money import CurrencyError, Money, to_major, to_minor
from app.providers.ports import (
    Bank,
    PaymentError,
    ProviderTransfer,
    ResolvedAccount,
    TransferRequest,
    VerifiedCharge,
    VirtualAccount,
    VirtualAccountRequest,
)

logger = logging.getLogger("paysplit.flutterwave")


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
    tx_ref: str | None = None
    flw_ref: str | None = None
    customer_email: str | None = None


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
        tx_ref=data.get("tx_ref") or data.get("txRef"),
        flw_ref=data.get("flw_ref") or data.get("flwRef"),
        customer_email=(data.get("customer") or {}).get("email"),
    )


def charge_from(data: dict) -> VerifiedCharge:
    currency = (data.get("currency") or "").upper()
    try:
        amount = to_minor(data.get("amount"), currency)
    except CurrencyError as exc:
        raise PaymentError(f"Unusable charge amount: {exc}", retryable=False) from exc
    meta = data.get("meta") or {}
    return VerifiedCharge(
        transaction_id=str(data.get("id")),
        status=map_status(data.get("status")).value,
        amount=amount,
        currency=currency,
        tx_ref=data.get("tx_ref"),
        flw_ref=data.get("flw_ref"),
        customer_email=(data.get("customer") or {}).get("email"),
        payer_name=meta.get("originatorname") if isinstance(meta, dict) else None,
        narration=data.get("narration"),
    )


# Test-mode reference suffixes that make Flutterwave's sandbox settle a transfer as successful or failed.
TEST_SUCCESS_SUFFIX = "_PMCKDU_1"
TEST_FAILURE_SUFFIX = "_PMCK_ST_FDU_1"

_TRANSFER_STATUS = {
    "successful": "succeeded",
    "success": "succeeded",
    "completed": "succeeded",
    "failed": "failed",
    "cancelled": "failed",
    "reversed": "reversed",
}


def transfer_status(raw: str | None) -> str:
    """NEW and PENDING (and anything unknown) stay pending; only explicit outcomes are final."""
    return _TRANSFER_STATUS.get((raw or "").lower(), "pending")


def transfer_from(data: dict) -> ProviderTransfer:
    currency = (data.get("currency") or "").upper() or None
    try:
        amount = to_minor(data.get("amount"), currency) if currency and data.get("amount") is not None else None
    except CurrencyError:
        amount = None
    return ProviderTransfer(
        transfer_id=str(data.get("id")),
        reference=data.get("reference") or "",
        status=transfer_status(data.get("status")),
        raw_status=data.get("status"),
        amount=amount,
        currency=currency,
        message=data.get("complete_message") or None,
    )


def local_phone(phone: str | None) -> str | None:
    return "0" + phone[4:] if phone and phone.startswith("+234") else phone


# Smile ID's sandbox NIN is 10 digits but Flutterwave requires 11; test mode sends this placeholder instead.
SANDBOX_NIN = "12345678901"


class FlutterwavePaymentProvider:
    name = "flutterwave"
    currency = "NGN"

    def __init__(self, secret_key: str, base_url: str = "https://api.flutterwave.com/v3",
                 timeout: float = 20, transport: httpx.BaseTransport | None = None) -> None:
        self._secret_key = secret_key
        self._sandbox = secret_key.startswith("FLWSECK_TEST")
        self._client = httpx.Client(base_url=base_url, timeout=timeout, transport=transport,
                                    headers={"Authorization": f"Bearer {secret_key}"})

    def _call(self, method: str, path: str, **kwargs) -> dict:
        if not self._secret_key:
            raise PaymentError("Flutterwave is not configured", retryable=False)
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise PaymentError(f"Flutterwave unreachable: {type(exc).__name__}", retryable=True) from exc
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code >= 500 or response.status_code == 429:
            raise PaymentError(f"Flutterwave HTTP {response.status_code}", retryable=True,
                               status_code=response.status_code)
        if response.status_code >= 400 or body.get("status") != "success":
            message = body.get("message") or f"Flutterwave HTTP {response.status_code}"
            logger.warning("Flutterwave %s %s -> %s: %s", method, path, response.status_code, message)
            raise PaymentError(message, retryable=False, status_code=response.status_code)
        return body.get("data") or {}

    def provision_virtual_account(self, request: VirtualAccountRequest) -> VirtualAccount:
        narration = f"{request.first_name} {request.last_name}"
        nin = SANDBOX_NIN if self._sandbox and len(request.nin) != 11 else request.nin
        data = self._call("POST", "/virtual-account-numbers", json={
            "email": request.email,
            "is_permanent": True,
            "nin": nin,
            "tx_ref": request.reference,
            "firstname": request.first_name,
            "lastname": request.last_name,
            "phonenumber": local_phone(request.phone),
            "narration": narration,
            "currency": request.currency,
        })
        if not data.get("account_number"):
            raise PaymentError("Flutterwave returned no account number", retryable=False)
        return VirtualAccount(account_number=str(data["account_number"]), account_name=narration,
                              bank_name=data.get("bank_name") or "", reference=request.reference,
                              order_ref=data.get("order_ref"))

    def list_banks(self) -> list[Bank]:
        data = self._call("GET", "/banks/NG")
        banks = {str(b["code"]): Bank(code=str(b["code"]), name=str(b["name"]).strip())
                 for b in data if b.get("code") and b.get("name")}
        return sorted(banks.values(), key=lambda b: b.name.lower())

    def resolve_account(self, bank_code: str, account_number: str) -> ResolvedAccount:
        try:
            data = self._call("POST", "/accounts/resolve",
                              json={"account_number": account_number, "account_bank": bank_code})
        except PaymentError as exc:
            # The test-mode resolve endpoint is often down (503 "contact support"); keep sandbox flows usable.
            if self._sandbox and exc.retryable:
                logger.warning("Flutterwave sandbox resolve unavailable; using a placeholder name")
                return ResolvedAccount(account_number, f"Sandbox Account {account_number[-4:]}", bank_code,
                                       simulated=True)
            raise
        name = (data.get("account_name") or "").strip()
        if not name:
            raise PaymentError("Account could not be resolved", retryable=False)
        return ResolvedAccount(str(data.get("account_number") or account_number), name, bank_code)

    def verify_transaction(self, transaction_id: str) -> VerifiedCharge:
        if not transaction_id.isdigit():
            raise PaymentError("Invalid Flutterwave transaction id", retryable=False)
        return charge_from(self._call("GET", f"/transactions/{transaction_id}/verify"))

    def initiate_transfer(self, request: TransferRequest) -> ProviderTransfer:
        """The reference is the idempotency key: Flutterwave refuses a second payout with the same one."""
        try:
            data = self._call("POST", "/transfers", json={
                "account_bank": request.bank_code,
                "account_number": request.account_number,
                "amount": float(to_major(Money(request.amount, request.currency))),
                "currency": request.currency,
                "debit_currency": request.currency,
                "narration": request.narration or "PaySplit transfer",
                "reference": request.reference,
                "beneficiary_name": request.account_name,
            })
        except PaymentError as exc:
            if "already exists" not in str(exc).lower():
                raise
            existing = self.find_transfer(request.reference)
            if existing is None:
                raise PaymentError("Duplicate reference but transfer not found yet", retryable=True) from exc
            return existing
        return transfer_from(data)

    def get_transfer(self, transfer_id: str) -> ProviderTransfer:
        return transfer_from(self._call("GET", f"/transfers/{transfer_id}"))

    def find_transfer(self, reference: str) -> ProviderTransfer | None:
        rows = self._call("GET", "/transfers", params={"reference": reference})
        match = next((r for r in rows or [] if isinstance(r, dict) and r.get("reference") == reference), None)
        return transfer_from(match) if match else None
