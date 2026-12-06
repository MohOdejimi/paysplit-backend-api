"""Beneficiary payouts: dispatch with a stable reference, retries, and the provider-status state machine.

Funds are already reserved (salary -> payable) when a transfer is created. From here a transfer ends in exactly one
ledger outcome: settled (payable -> external), released (payable -> salary), or settled then refunded on reversal.
"""

import logging
import uuid
from collections import Counter
from datetime import timedelta

from fastapi import BackgroundTasks
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from app.core.errors import AppError
from app.db.base import utcnow
from app.db.models import (
    ExecutionStatus,
    ItemStatus,
    SplitExecution,
    SplitExecutionItem,
    Transfer,
    TransferAttempt,
    TransferStatus,
    User,
)
from app.db.models.transfer import IN_FLIGHT
from app.domain.money import Money
from app.providers import flutterwave
from app.providers.flutterwave import FlutterwaveEvent
from app.providers.payments import PaymentRouter
from app.providers.ports import PaymentError, PaymentProvider, ProviderTransfer, TransferRequest
from app.services import kyc_service, ledger_service
from app.services import notification_service as notify
from app.services.auth_service import audit

logger = logging.getLogger("paysplit.transfers")

MAX_ATTEMPTS = 3
BACKOFF = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15))
SIMULATED = "SIMULATED"


def _log(db: Session, t: Transfer, action: str, outcome: str, provider_status: str | None = None,
         error: str | None = None, retryable: bool | None = None) -> None:
    db.add(TransferAttempt(transfer_id=t.id, action=action, outcome=outcome, provider_status=provider_status,
                           error=(error or "")[:255] or None, retryable=retryable))


def _locked(db: Session, transfer_id: uuid.UUID) -> Transfer | None:
    return db.scalar(select(Transfer).where(Transfer.id == transfer_id).with_for_update()
                     .execution_options(populate_existing=True))


def _provider(db: Session, router: PaymentRouter, t: Transfer) -> PaymentProvider:
    if t.provider and (provider := router.by_name(t.provider)):
        return provider
    return router.for_country(db.get(User, t.user_id).country)


def _limit_breach(db: Session, t: Transfer) -> str | None:
    user = db.get(User, t.user_id)
    limits = kyc_service.limits(kyc_service.status_of(db, user))
    if t.amount > limits.per_transfer_limit_kobo:
        return "over_per_transfer_limit"
    day_start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    sent_today = db.scalar(select(func.coalesce(func.sum(Transfer.amount), 0)).where(
        Transfer.user_id == t.user_id, Transfer.id != t.id, Transfer.created_at >= day_start,
        Transfer.status.in_([TransferStatus.PROCESSING, TransferStatus.RETRYING, TransferStatus.SUCCESS])))
    if sent_today + t.amount > limits.daily_limit_kobo:
        return "over_daily_limit"
    return None


def _schedule_retry(db: Session, t: Transfer, error: str) -> None:
    t.status = TransferStatus.RETRYING
    t.last_error = error[:255]
    t.next_attempt_at = utcnow() + BACKOFF[min(max(t.attempts, 1), len(BACKOFF)) - 1]
    user = db.get(User, t.user_id)
    notify.record(db, user, "transfer_retrying", f"transfer_retrying:{t.id}:{t.attempts}",
                  notify.transfer_retrying(user, Money(t.amount, t.currency), t.account_name, t.account_number,
                                           max(t.attempts, 1)), transfer_id=t.id)


def _notify_final(db: Session, t: Transfer) -> None:
    user = db.get(User, t.user_id)
    money = Money(t.amount, t.currency)
    if t.status == TransferStatus.SUCCESS:
        notify.record(db, user, "transfer_receipt", f"transfer_receipt:{t.id}",
                      notify.transfer_receipt(user, money, t.account_name, t.account_number, t.reference),
                      transfer_id=t.id, journal_entry_id=t.reserve_entry_id)
    else:
        notify.record(db, user, "transfer_failed", f"transfer_{t.status}:{t.id}",
                      notify.transfer_failed(user, money, t.account_name, t.account_number, t.status, t.last_error),
                      transfer_id=t.id)


def _update_item(db: Session, t: Transfer, status: str, reason: str | None) -> None:
    from app.services.split_service import refresh_status

    item = t.item
    if item is None:
        return
    item.status, item.reason = status, reason
    execution = item.execution
    refresh_status(execution)
    if execution.status != ExecutionStatus.PENDING:
        audit(db, "split.completed", None, t.user_id, execution_id=str(execution.id), status=execution.status)


def apply_status(db: Session, t: Transfer, status: str, raw: str | None, message: str | None, source: str) -> bool:
    """Moves a locked transfer forward. Final states never regress; replays and stale events change nothing."""
    t.provider_status = (raw or t.provider_status or "")[:30] or None
    money = Money(t.amount, t.currency)
    if status == "pending":
        if t.status in (TransferStatus.PENDING, TransferStatus.RETRYING):
            t.status, t.next_attempt_at = TransferStatus.PROCESSING, None
            return True
        return False

    previous = t.status
    if status == "succeeded" and t.status in IN_FLIGHT:
        t.settle_entry_id = ledger_service.settle_transfer(db, t.user_id, money, f"transfer:{t.id}:settle").id
        t.status, t.last_error = TransferStatus.SUCCESS, None
        _update_item(db, t, ItemStatus.SUCCESS, None)
    elif status in ("failed", "reversed") and t.status in IN_FLIGHT:
        t.return_entry_id = ledger_service.release_transfer(db, t.user_id, money, f"transfer:{t.id}:release").id
        t.status = TransferStatus.FAILED if status == "failed" else TransferStatus.REVERSED
        t.last_error = (message or t.last_error or status)[:255]
        _update_item(db, t, ItemStatus.FAILED, f"transfer_{t.status}")
    elif status in ("failed", "reversed") and t.status == TransferStatus.SUCCESS:
        # The provider paid and later took it back: its own event, refunded with a new entry.
        t.return_entry_id = ledger_service.refund_transfer(db, t.user_id, money, f"transfer:{t.id}:refund").id
        t.status, t.last_error = TransferStatus.REVERSED, (message or "reversed by provider")[:255]
        _update_item(db, t, ItemStatus.FAILED, "transfer_reversed")
    else:
        if status == "succeeded" and t.status in (TransferStatus.FAILED, TransferStatus.REVERSED):
            from app.services import reconciliation_service
            reconciliation_service.flag(db, "succeeded_after_release", "transfer", t.id, t.user_id, t.status, raw,
                                        "Provider reports success after the funds were returned to salary")
        return False

    t.next_attempt_at, t.completed_at = None, utcnow()
    audit(db, f"transfer.{t.status}", None, t.user_id, transfer_id=str(t.id), previous=previous, source=source,
          amount=t.amount, currency=t.currency)
    _notify_final(db, t)
    return True


def _adopt(db: Session, t: Transfer, found: ProviderTransfer, source: str) -> None:
    t.provider_transfer_id = t.provider_transfer_id or found.transfer_id
    apply_status(db, t, found.status, found.raw_status, found.message, source)


def _fail(db: Session, t: Transfer, reason: str) -> None:
    t.last_error = reason[:255]
    apply_status(db, t, "failed", None, reason, "dispatch")


def dispatch(db: Session, router: PaymentRouter, transfer_id: uuid.UUID) -> Transfer | None:
    """Sends (or re-checks) one due transfer. Commits; safe to call concurrently for the same transfer."""
    t = _locked(db, transfer_id)
    due = t is not None and t.status in (TransferStatus.PENDING, TransferStatus.RETRYING) and (
        t.next_attempt_at is None or t.next_attempt_at <= utcnow())
    if not due:
        db.rollback()
        return t
    provider = _provider(db, router, t)
    t.provider = provider.name

    if t.attempts == 0 and (breach := _limit_breach(db, t)):
        _fail(db, t, breach)
        db.commit()
        return t

    if t.attempts:
        # A previous send may have reached the provider even though we saw an error: look before resending.
        try:
            found = provider.find_transfer(t.reference)
        except PaymentError as exc:
            _log(db, t, "lookup", "error", error=str(exc), retryable=exc.retryable)
            _schedule_retry(db, t, str(exc))
            db.commit()
            return t
        _log(db, t, "lookup", "ok" if found else "not_found", found.raw_status if found else None)
        if found:
            _adopt(db, t, found, "lookup")
            db.commit()
            return t
        if t.attempts >= MAX_ATTEMPTS:
            _fail(db, t, f"gave up after {t.attempts} attempts: {t.last_error or 'provider error'}")
            db.commit()
            return t

    t.attempts += 1
    try:
        result = provider.initiate_transfer(TransferRequest(
            reference=t.reference, amount=t.amount, currency=t.currency, bank_code=t.bank_code,
            account_number=t.account_number, account_name=t.account_name, narration=t.narration))
    except PaymentError as exc:
        _log(db, t, "initiate", "error", error=str(exc), retryable=exc.retryable)
        if exc.retryable:
            _schedule_retry(db, t, str(exc))
        else:
            _fail(db, t, str(exc))
        db.commit()
        return t
    _log(db, t, "initiate", "ok", result.raw_status)
    _adopt(db, t, result, "initiate")
    db.commit()
    return t


def due_ids(db: Session, limit: int = 50) -> list[uuid.UUID]:
    now = utcnow()
    return list(db.scalars(select(Transfer.id).where(
        (Transfer.status == TransferStatus.PENDING)
        | ((Transfer.status == TransferStatus.RETRYING) & (Transfer.next_attempt_at <= now))
    ).order_by(Transfer.created_at).limit(limit)))


def _dispatch_all(db: Session, router: PaymentRouter, ids: list[uuid.UUID]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for transfer_id in ids:
        try:
            t = dispatch(db, router, transfer_id)
            counts[t.status if t else "missing"] += 1
        except Exception:
            db.rollback()
            logger.exception("Dispatch failed for transfer=%s", transfer_id)
            counts["error"] += 1
    return dict(counts)


def process_due(db: Session, router: PaymentRouter, limit: int = 50) -> dict[str, int]:
    return _dispatch_all(db, router, due_ids(db, limit))


def dispatch_execution(db: Session, router: PaymentRouter, execution_id: uuid.UUID) -> dict[str, int]:
    ids = list(db.scalars(select(Transfer.id).join(
        SplitExecutionItem, SplitExecutionItem.id == Transfer.split_execution_item_id).where(
        SplitExecutionItem.execution_id == execution_id, Transfer.status == TransferStatus.PENDING)))
    return _dispatch_all(db, router, ids)


def dispatch_for_execution(factory: sessionmaker, router: PaymentRouter, execution_id: uuid.UUID) -> None:
    with factory() as db:
        dispatch_execution(db, router, execution_id)


def schedule(background: BackgroundTasks, factory: sessionmaker, router: PaymentRouter,
             execution: SplitExecution | None) -> None:
    """Send a split's transfers right after the response; the scheduled job picks up anything missed."""
    if execution is not None and execution.status == ExecutionStatus.PENDING:
        background.add_task(dispatch_for_execution, factory, router, execution.id)


def handle_webhook(db: Session, provider: PaymentProvider, event: FlutterwaveEvent, payload: dict) -> str:
    from app.services.salary_service import store_event

    if not (event.provider_id or event.reference):
        return "ignored"
    key = f"transfer:{event.provider_id or event.reference}:{(event.raw_status or '').lower()}"
    stored = store_event(db, provider.name, key[:128], (event.event or "transfer")[:64], payload)
    if stored.processed_at is not None:
        return "duplicate"
    match = Transfer.reference == event.reference if event.reference else None
    if event.provider_id:
        by_id = Transfer.provider_transfer_id == event.provider_id
        match = by_id if match is None else (by_id | match)
    t = db.scalar(select(Transfer).where(match).with_for_update().execution_options(populate_existing=True))
    if t is None:
        stored.processed_at, stored.error = utcnow(), "unknown transfer"
        db.commit()
        return "unmatched"
    # verif-hash doesn't sign the body, so the status we act on comes from the provider's API.
    verified = provider.get_transfer(t.provider_transfer_id or event.provider_id)
    if verified.reference and verified.reference != t.reference:
        stored.processed_at, stored.error = utcnow(), "reference mismatch"
        db.commit()
        return "mismatch"
    if verified.status == "pending" and flutterwave.transfer_status(event.raw_status) != "pending":
        raise PaymentError("Transfer is still pending at the provider", retryable=True)
    _log(db, t, "webhook", "ok", verified.raw_status)
    t.provider_transfer_id = t.provider_transfer_id or verified.transfer_id
    changed = apply_status(db, t, verified.status, verified.raw_status, verified.message, "webhook")
    stored.processed_at = utcnow()
    db.commit()
    return "applied" if changed else "no_change"


SIMULATED_OUTCOMES = {"success": "succeeded", "failed": "failed", "reversed": "reversed"}


def simulate(db: Session, transfer_id: uuid.UUID, outcome: str) -> tuple[Transfer, bool]:
    t = _locked(db, transfer_id)
    if t is None:
        raise AppError(404, "TRANSFER_NOT_FOUND", "Transfer not found.")
    _log(db, t, "simulate", "ok", f"{SIMULATED}_{outcome.upper()}")
    changed = apply_status(db, t, SIMULATED_OUTCOMES[outcome], f"{SIMULATED}_{outcome.upper()}",
                           f"Simulated {outcome}", "simulate")
    db.commit()
    return t, changed


# ---- reads ------------------------------------------------------------------------------------

def get(db: Session, user: User | None, transfer_id: uuid.UUID) -> Transfer:
    query = select(Transfer).where(Transfer.id == transfer_id).options(selectinload(Transfer.attempt_log),
                                                                        selectinload(Transfer.item))
    if user is not None:
        query = query.where(Transfer.user_id == user.id)
    t = db.scalar(query)
    if t is None:
        raise AppError(404, "TRANSFER_NOT_FOUND", "Transfer not found.")
    return t


def list_transfers(db: Session, user: User, status: str | None, page: int, page_size: int
                   ) -> tuple[list[Transfer], int]:
    query = select(Transfer).where(Transfer.user_id == user.id)
    if status:
        query = query.where(Transfer.status == status)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(query.options(selectinload(Transfer.item)).order_by(Transfer.created_at.desc())
                      .offset((page - 1) * page_size).limit(page_size)).all()
    return list(rows), total
