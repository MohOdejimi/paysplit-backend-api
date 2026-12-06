"""Compares our transfers and pay-ins with the provider. Fixes what it safely can; flags the rest."""

import logging
import uuid
from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.base import utcnow
from app.db.models import IncomingPayment, PayinSource, ReconciliationIssue, Transfer, TransferStatus, WebhookEvent
from app.db.models.transfer import FINAL
from app.providers import flutterwave
from app.providers.payments import PaymentRouter
from app.providers.ports import PaymentError

logger = logging.getLogger("paysplit.reconciliation")

STALE_AFTER = timedelta(minutes=30)
WEBHOOK_GRACE = timedelta(minutes=5)
LOOKBACK = timedelta(days=1)
_LOCAL_TO_PROVIDER = {TransferStatus.SUCCESS: "succeeded", TransferStatus.FAILED: "failed",
                      TransferStatus.REVERSED: "reversed"}


def flag(db: Session, kind: str, subject_type: str, subject_id: uuid.UUID, user_id: uuid.UUID | None,
         local_status: str | None, provider_status: str | None, detail: str) -> ReconciliationIssue:
    issue = db.scalar(select(ReconciliationIssue).where(ReconciliationIssue.kind == kind,
                                                        ReconciliationIssue.subject_id == subject_id))
    if issue is None:
        issue = ReconciliationIssue(kind=kind, subject_type=subject_type, subject_id=subject_id, user_id=user_id)
        db.add(issue)
    else:
        issue.occurrences += 1
        issue.last_seen_at = utcnow()
        issue.resolved_at = issue.resolved_by = issue.resolution_note = None
    issue.local_status, issue.provider_status, issue.detail = local_status, (provider_status or None), detail[:255]
    logger.warning("Reconciliation issue %s on %s %s: %s", kind, subject_type, subject_id, detail)
    return issue


def _stale_transfers(db: Session, router: PaymentRouter, now: datetime, report: Counter) -> None:
    from app.services import transfer_service

    ids = db.scalars(select(Transfer.id).where(
        Transfer.status.in_([TransferStatus.PROCESSING, TransferStatus.RETRYING]),
        Transfer.updated_at < now - STALE_AFTER)).all()
    for transfer_id in ids:
        t = transfer_service._locked(db, transfer_id)
        provider = router.by_name(t.provider or "") if t else None
        if t is None or provider is None:
            db.rollback()
            continue
        try:
            found = (provider.get_transfer(t.provider_transfer_id) if t.provider_transfer_id
                     else provider.find_transfer(t.reference))
        except PaymentError as exc:
            if exc.status_code != 404:
                db.rollback()
                report["provider_errors"] += 1
                continue
            found = None
        report["transfers_checked"] += 1
        if found is None:
            transfer_service._log(db, t, "reconcile", "not_found")
            if t.status == TransferStatus.PROCESSING:
                flag(db, "transfer_missing_at_provider", "transfer", t.id, t.user_id, t.status, None,
                     "Transfer is processing locally but the provider has no record of it")
                report["issues"] += 1
        else:
            transfer_service._log(db, t, "reconcile", "ok", found.raw_status)
            t.provider_transfer_id = t.provider_transfer_id or found.transfer_id
            if transfer_service.apply_status(db, t, found.status, found.raw_status, found.message, "reconcile"):
                report["transfers_fixed"] += 1
            else:
                report["still_pending"] += 1
                t.updated_at = utcnow()
        db.commit()


def _finished_transfers(db: Session, router: PaymentRouter, now: datetime, report: Counter) -> None:
    from app.services import transfer_service

    ids = db.scalars(select(Transfer.id).where(
        Transfer.status.in_(FINAL), Transfer.provider_transfer_id.is_not(None),
        Transfer.completed_at >= now - LOOKBACK)).all()
    for transfer_id in ids:
        t = transfer_service._locked(db, transfer_id)
        provider = router.by_name(t.provider or "") if t else None
        if t is None or provider is None or (t.provider_status or "").startswith(transfer_service.SIMULATED):
            db.rollback()
            continue
        try:
            found = provider.get_transfer(t.provider_transfer_id)
        except PaymentError:
            db.rollback()
            report["provider_errors"] += 1
            continue
        report["transfers_checked"] += 1
        if t.status == TransferStatus.SUCCESS and found.status in ("failed", "reversed"):
            if transfer_service.apply_status(db, t, found.status, found.raw_status, found.message, "reconcile"):
                report["transfers_fixed"] += 1
        elif found.status != _LOCAL_TO_PROVIDER[t.status] and not (
                t.status == TransferStatus.REVERSED and found.status == "failed"):
            flag(db, "transfer_status_mismatch", "transfer", t.id, t.user_id, t.status, found.raw_status,
                 f"Local {t.status}, provider {found.raw_status}")
            report["issues"] += 1
        if found.amount is not None and found.amount != t.amount:
            flag(db, "transfer_amount_mismatch", "transfer", t.id, t.user_id, t.status, found.raw_status,
                 f"Local amount {t.amount}, provider amount {found.amount}")
            report["issues"] += 1
        db.commit()


def _payments(db: Session, router: PaymentRouter, now: datetime, report: Counter) -> None:
    rows = db.scalars(select(IncomingPayment).where(
        IncomingPayment.source != PayinSource.SIMULATED, IncomingPayment.created_at >= now - LOOKBACK)).all()
    for payment in rows:
        provider = router.by_name(payment.provider)
        if provider is None:
            continue
        try:
            charge = provider.verify_transaction(payment.provider_transaction_id)
        except PaymentError:
            report["provider_errors"] += 1
            continue
        report["payments_checked"] += 1
        if charge.status != "succeeded" or charge.amount != payment.amount or charge.currency != payment.currency:
            flag(db, "payment_mismatch", "payment", payment.id, payment.user_id, payment.status, charge.status,
                 f"Recorded {payment.amount} {payment.currency}; provider {charge.status} "
                 f"{charge.amount} {charge.currency}")
            report["issues"] += 1
    db.commit()


def _missed_charge_events(db: Session, router: PaymentRouter, now: datetime, report: Counter) -> None:
    """Charge webhooks we stored but never finished (provider down, crash): process them again."""
    from app.services import salary_service

    events = db.scalars(select(WebhookEvent).where(
        WebhookEvent.event_key.like("charge:%"), WebhookEvent.processed_at.is_(None),
        WebhookEvent.payload.is_not(None), WebhookEvent.received_at < now - WEBHOOK_GRACE)).all()
    for stored in events:
        provider = router.by_name(stored.provider)
        if provider is None:
            continue
        try:
            outcome = salary_service.handle_flutterwave_charge(
                db, provider, flutterwave.parse_webhook(stored.payload), stored.payload)
            report[f"payins_{outcome.status}"] += 1
        except PaymentError:
            db.rollback()
            report["provider_errors"] += 1


def run(db: Session, router: PaymentRouter, now: datetime | None = None) -> dict[str, int]:
    now = now or utcnow()
    report: Counter[str] = Counter()
    for step in (_stale_transfers, _finished_transfers, _payments, _missed_charge_events):
        try:
            step(db, router, now, report)
        except Exception:
            db.rollback()
            logger.exception("Reconciliation step %s failed", step.__name__)
            report["step_errors"] += 1
    return dict(report)


def issues(db: Session, resolved: bool | None, page: int, page_size: int) -> tuple[list[ReconciliationIssue], int]:
    query = select(ReconciliationIssue)
    if resolved is not None:
        query = query.where(ReconciliationIssue.resolved_at.is_not(None) if resolved
                            else ReconciliationIssue.resolved_at.is_(None))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(query.order_by(ReconciliationIssue.last_seen_at.desc())
                      .offset((page - 1) * page_size).limit(page_size)).all()
    return list(rows), total


def resolve(db: Session, issue_id: uuid.UUID, admin_id: uuid.UUID, note: str) -> ReconciliationIssue:
    issue = db.get(ReconciliationIssue, issue_id)
    if issue is None:
        raise AppError(404, "ISSUE_NOT_FOUND", "Reconciliation issue not found.")
    issue.resolved_at, issue.resolved_by, issue.resolution_note = utcnow(), admin_id, note[:255]
    db.commit()
    return issue
