"""Scheduled jobs, triggered by an external cron through POST /internal/jobs/{name}.

Free hosts sleep, so nothing here runs in-process on a timer. Every job is safe to call any number of times:
job_runs allows one run per job and period, and per-user emails get their own (job, period, user) claim.
"""

import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.base import utcnow
from app.db.models import (
    DestinationType,
    ExecutionStatus,
    IncomingPayment,
    ItemStatus,
    SalaryAccount,
    SalaryAccountStatus,
    SplitExecution,
    SplitExecutionItem,
    Transfer,
    TransferStatus,
    User,
    UserStatus,
    Wallet,
)
from app.domain.money import Money
from app.domain.salary import next_salary_date
from app.domain.split_engine import Method
from app.providers.payments import PaymentRouter
from app.providers.ports import EmailProvider
from app.services import (
    job_service,
    ledger_service,
    notification_service,
    reconciliation_service,
    rule_service,
    split_service,
    transfer_service,
)

logger = logging.getLogger("paysplit.jobs")

# Pay-ins younger than this are still being split by the request that recorded them.
SPLIT_GRACE = timedelta(minutes=2)
SPLIT_LOOKBACK = timedelta(days=3)


@dataclass(frozen=True)
class JobContext:
    router: PaymentRouter
    email: EmailProvider
    now: datetime


@dataclass(frozen=True)
class Job:
    name: str
    interval: timedelta
    run: Callable[[Session, JobContext], dict[str, int]]


@dataclass(frozen=True)
class JobOutcome:
    job: str
    period: str
    status: str  # succeeded | failed | already_ran | running
    counts: dict[str, int]
    error: str | None = None


def process_pending_splits(db: Session, ctx: JobContext) -> dict[str, int]:
    """Confirmed pay-ins that never got their automatic split (crash, deploy mid-request) are split now."""
    counts: Counter[str] = Counter()
    ids = list(db.scalars(
        select(IncomingPayment.id)
        .outerjoin(SplitExecution, SplitExecution.incoming_payment_id == IncomingPayment.id)
        .where(SplitExecution.id.is_(None), IncomingPayment.status == "confirmed",
               IncomingPayment.confirmed_at >= ctx.now - SPLIT_LOOKBACK,
               IncomingPayment.confirmed_at <= ctx.now - SPLIT_GRACE)
        .order_by(IncomingPayment.confirmed_at).limit(100)))
    db.rollback()
    for payment_id in ids:
        try:
            execution = split_service.run_for_payment(db, db.get(IncomingPayment, payment_id))
        except Exception:
            db.rollback()
            logger.exception("Scheduled split failed for payment=%s", payment_id)
            counts["error"] += 1
            continue
        if execution is None:
            counts["cycle_already_split"] += 1
            continue
        counts[f"split_{execution.status}"] += 1
        if execution.status == ExecutionStatus.PENDING:
            for status, n in transfer_service.dispatch_execution(db, ctx.router, execution.id).items():
                counts[f"transfers_{status}"] += n
    return dict(counts)


def dispatch_transfers(db: Session, ctx: JobContext) -> dict[str, int]:
    return transfer_service.process_due(db, ctx.router)


def reconcile(db: Session, ctx: JobContext) -> dict[str, int]:
    return reconciliation_service.run(db, ctx.router, ctx.now)


def _salary_users(db: Session) -> list[tuple[User, SalaryAccount]]:
    rows = db.execute(select(User, SalaryAccount).join(SalaryAccount, SalaryAccount.user_id == User.id).where(
        User.status == UserStatus.ACTIVE, SalaryAccount.status == SalaryAccountStatus.ACTIVE)).all()
    return [(u, a) for u, a in rows]


def _send_once(db: Session, ctx: JobContext, job: str, period: str, user: User, message, kind: str) -> str:
    run, state = job_service.claim(db, job, period, str(user.id), now=ctx.now)
    if run is None:
        return "already_sent"
    enabled = notification_service.email_enabled(user, kind)
    if enabled:
        try:
            ctx.email.send(message)
        except Exception as exc:
            logger.exception("%s email failed for user=%s", job, user.id)
            job_service.fail(db, run, f"{type(exc).__name__}: {exc}")
            return "error"
    notification_service.record(db, user, kind, f"{kind}:{user.id}:{period}", message, direct=enabled)
    job_service.finish(db, run)
    return "sent" if enabled else "opted_out"


def _rule_line(db: Session, rule) -> str:
    if rule.method == Method.PERCENTAGE:
        amount = f"{rule.percentage_bps / 100:.2f}% of your salary"
    else:
        amount = Money(rule.fixed_amount, rule.currency).format()
    destination = rule_service.destination_label(db, rule) or rule.destination_type
    return f"{rule.name}: {amount} to {destination}"


def upcoming_split_reminders(db: Session, ctx: JobContext) -> dict[str, int]:
    """The day before the expected salary date (user's timezone), list the rules that will run."""
    counts: Counter[str] = Counter()
    for user, _ in _salary_users(db):
        if user.expected_salary_day is None:
            continue
        tomorrow = ctx.now.astimezone(ZoneInfo(user.timezone)).date() + timedelta(days=1)
        if next_salary_date(user.expected_salary_day, tomorrow) != tomorrow:
            continue
        rules = sorted(rule_service.active_rules(db, user), key=lambda r: (r.priority, r.created_at))
        if not rules:
            counts["no_active_rules"] += 1
            continue
        message = notification_service.upcoming_split(user, tomorrow, [_rule_line(db, r) for r in rules])
        counts[_send_once(db, ctx, "upcoming_split_reminders", tomorrow.isoformat(), user, message,
                          "upcoming_split")] += 1
    return dict(counts)


def _month_bounds(now: datetime, tz: ZoneInfo) -> tuple[str, datetime, datetime]:
    """Last calendar month in the user's timezone, as (YYYY-MM, start UTC, end UTC)."""
    local = now.astimezone(tz)
    end = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    start = (end - timedelta(days=1)).replace(day=1)
    return f"{start:%Y-%m}", start.astimezone(UTC), end.astimezone(UTC)


def month_totals(db: Session, user: User, currency: str, start: datetime, end: datetime) -> dict[str, int]:
    def total(query) -> int:
        return int(db.scalar(query) or 0)

    payins = (IncomingPayment.user_id == user.id, IncomingPayment.currency == currency,
              IncomingPayment.confirmed_at >= start, IncomingPayment.confirmed_at < end)
    in_month = (SplitExecution.user_id == user.id, SplitExecution.currency == currency,
                SplitExecution.created_at >= start, SplitExecution.created_at < end)
    finished = (Transfer.user_id == user.id, Transfer.currency == currency,
                Transfer.completed_at >= start, Transfer.completed_at < end)
    return {
        "received": total(select(func.sum(IncomingPayment.amount)).where(*payins)),
        "payins": total(select(func.count()).select_from(IncomingPayment).where(*payins)),
        "splits": total(select(func.count()).select_from(SplitExecution).where(*in_month)),
        "to_wallets": total(select(func.sum(SplitExecutionItem.allocated))
                            .join(SplitExecution, SplitExecution.id == SplitExecutionItem.execution_id)
                            .where(*in_month, SplitExecutionItem.destination_type == DestinationType.WALLET,
                                   SplitExecutionItem.status == ItemStatus.SUCCESS)),
        "sent": total(select(func.sum(Transfer.amount)).where(*finished, Transfer.status == TransferStatus.SUCCESS)),
        "returned": total(select(func.sum(Transfer.amount)).where(
            *finished, Transfer.status.in_([TransferStatus.FAILED, TransferStatus.REVERSED]))),
    }


def monthly_summary(db: Session, ctx: JobContext) -> dict[str, int]:
    """Once the user's month has turned, email last month's totals and current balances."""
    counts: Counter[str] = Counter()
    for user, account in _salary_users(db):
        month, start, end = _month_bounds(ctx.now, ZoneInfo(user.timezone))
        if account.created_at >= end:
            continue
        totals = month_totals(db, user, account.currency, start, end)
        salary = ledger_service.balance(db, ledger_service.salary_account(db, user.id, account.currency))
        wallets = [(w.name, ledger_service.balance(db, ledger_service.wallet_account(db, user.id, w.id, w.currency)))
                   for w in db.scalars(select(Wallet).where(Wallet.user_id == user.id, Wallet.deleted_at.is_(None))
                                       .order_by(Wallet.created_at))]
        db.commit()
        message = notification_service.monthly_summary(
            user, start.astimezone(ZoneInfo(user.timezone)), totals,
            account.currency, salary, wallets)
        counts[_send_once(db, ctx, "monthly_summary", month, user, message, "monthly_summary")] += 1
    return dict(counts)


def send_notifications(db: Session, ctx: JobContext) -> dict[str, int]:
    """The email outbox: sends pending notification emails and retries failed ones."""
    return notification_service.deliver(db, ctx.email, now=ctx.now)


JOBS: dict[str, Job] = {job.name: job for job in (
    Job("process_pending_splits", timedelta(minutes=5), process_pending_splits),
    Job("dispatch_transfers", timedelta(minutes=1), dispatch_transfers),
    Job("reconcile", timedelta(minutes=15), reconcile),
    Job("upcoming_split_reminders", timedelta(hours=1), upcoming_split_reminders),
    Job("monthly_summary", timedelta(hours=1), monthly_summary),
    Job("send_notifications", timedelta(minutes=1), send_notifications),
)}


def run(db: Session, name: str, router: PaymentRouter, email: EmailProvider, trigger: str = "cron",
        now: datetime | None = None) -> JobOutcome:
    job = JOBS.get(name)
    if job is None:
        raise AppError(404, "JOB_NOT_FOUND", "No job with that name.", details={"jobs": sorted(JOBS)})
    now = now or utcnow()
    # Cron calls share the period bucket; an admin's manual run always gets its own.
    period = f"admin:{now:%Y-%m-%dT%H:%M:%S}Z" if trigger == "admin" else job_service.period_for(now, job.interval)
    claimed, state = job_service.claim(db, name, period, trigger=trigger, now=now)
    if claimed is None:
        return JobOutcome(name, period, state, {})
    try:
        counts = job.run(db, JobContext(router, email, now))
    except Exception as exc:
        db.rollback()
        logger.exception("Job %s failed period=%s", name, period)
        error = f"{type(exc).__name__}: {exc}"
        job_service.fail(db, claimed, error)
        return JobOutcome(name, period, "failed", {}, error[:255])
    job_service.finish(db, claimed, counts)
    logger.info("Job %s period=%s -> %s", name, period, counts)
    return JobOutcome(name, period, "succeeded", counts)
