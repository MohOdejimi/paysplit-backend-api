import logging
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.config import settings
from app.core.errors import AppError
from app.db.base import utcnow
from app.db.models import (
    Beneficiary,
    DestinationType,
    ExecutionStatus,
    IncomingPayment,
    ItemStatus,
    LedgerAccount,
    SplitExecution,
    SplitExecutionItem,
    SplitRule,
    SplitTrigger,
    Transfer,
    TransferStatus,
    User,
    Wallet,
)
from app.domain import split_engine
from app.domain.money import Money
from app.providers import flutterwave
from app.services import ledger_service, rule_service
from app.services import notification_service as notify
from app.services.auth_service import audit

logger = logging.getLogger("paysplit.splits")

DEFAULT_CURRENCY = "NGN"
DESTINATION_UNAVAILABLE = "destination_unavailable"


def new_transfer_reference() -> str:
    """ps_<uuid>, sent unchanged on every retry. In test mode the suffix picks the sandbox outcome."""
    reference = f"ps_{uuid.uuid4().hex}"
    if settings.flw_test_mode:
        failed = settings.flw_test_transfer_outcome == "failed"
        reference += flutterwave.TEST_FAILURE_SUFFIX if failed else flutterwave.TEST_SUCCESS_SUFFIX
    return reference


def pay_cycle(user: User, at: datetime) -> str:
    return at.astimezone(ZoneInfo(user.timezone)).strftime("%Y-%m")


def _locked_salary_balance(db: Session, user: User, currency: str) -> int:
    """Row lock on the user's salary ledger account: concurrent runs for one user queue here."""
    account = ledger_service.salary_account(db, user.id, currency)
    locked = db.scalar(select(LedgerAccount).where(LedgerAccount.id == account.id).with_for_update()
                       .execution_options(populate_existing=True))
    return locked.balance


def unallocated(db: Session, user: User, currency: str = DEFAULT_CURRENCY) -> int:
    return ledger_service.balance(db, ledger_service.salary_account(db, user.id, currency)).amount


def _destinations(db: Session, rules: list[SplitRule]) -> dict[uuid.UUID, Wallet | Beneficiary]:
    wallet_ids = [r.destination_id for r in rules if r.destination_type == DestinationType.WALLET]
    beneficiary_ids = [r.destination_id for r in rules if r.destination_type == DestinationType.BENEFICIARY]
    found: dict[uuid.UUID, Wallet | Beneficiary] = {}
    if wallet_ids:
        found |= {w.id: w for w in db.scalars(select(Wallet).where(Wallet.id.in_(wallet_ids),
                                                                   Wallet.deleted_at.is_(None)))}
    if beneficiary_ids:
        found |= {b.id: b for b in db.scalars(select(Beneficiary).where(Beneficiary.id.in_(beneficiary_ids),
                                                                        Beneficiary.deleted_at.is_(None)))}
    return found


def _label(destination: Wallet | Beneficiary | None) -> str | None:
    if isinstance(destination, Wallet):
        return destination.name
    if isinstance(destination, Beneficiary):
        return destination.nickname or destination.account_name
    return None


def roll_up(items: list[SplitExecutionItem]) -> tuple[str, str | None]:
    if not items:
        return ExecutionStatus.FAILED, "no_active_rules"
    statuses = {i.status for i in items}
    if ItemStatus.PENDING in statuses:
        return ExecutionStatus.PENDING, None
    if statuses == {ItemStatus.SUCCESS}:
        return ExecutionStatus.SUCCESSFUL, None
    if ItemStatus.SUCCESS in statuses:
        return ExecutionStatus.PARTIALLY_COMPLETED, None
    return ExecutionStatus.FAILED, "nothing_allocated"


def refresh_status(execution: SplitExecution) -> None:
    """Re-derive the run's status from its items; Phase 8 calls this when transfers settle."""
    execution.status, execution.failure_reason = roll_up(execution.items)
    execution.completed_at = None if execution.status == ExecutionStatus.PENDING else (
        execution.completed_at or utcnow())


def _apply(db: Session, user: User, execution: SplitExecution, rules: list[SplitRule],
           plan: split_engine.SplitPlan) -> None:
    by_id = {r.id: r for r in rules}
    destinations = _destinations(db, rules)
    allocated = 0
    for position, planned in enumerate(plan.items, start=1):
        rule = by_id[planned.rule.id]
        destination = destinations.get(rule.destination_id)
        item = SplitExecutionItem(
            position=position, rule_id=rule.id, rule_name=rule.name, destination_type=rule.destination_type,
            destination_id=rule.destination_id, destination_name=_label(destination), method=rule.method,
            value=rule.value, priority=rule.priority, requested=planned.requested, allocated=0,
            status=ItemStatus.PENDING)
        execution.items.append(item)
        if planned.status == split_engine.ItemStatus.SKIPPED:
            item.status, item.reason = ItemStatus.SKIPPED, planned.reason
            continue
        if destination is None:
            item.status, item.reason = ItemStatus.SKIPPED, DESTINATION_UNAVAILABLE
            continue
        db.flush()
        money = Money(planned.allocated, execution.currency)
        reference = f"split:{execution.reference}:{position}"
        if isinstance(destination, Wallet):
            entry = ledger_service.allocate_to_wallet(db, user.id, destination.id, money, reference, execution.id)
            item.status = ItemStatus.SUCCESS
        else:
            entry = ledger_service.reserve_transfer(db, user.id, money, reference, execution.id)
            db.add(Transfer(reference=new_transfer_reference(), user_id=user.id, split_execution_item_id=item.id,
                            beneficiary_id=destination.id, amount=money.amount, currency=money.currency,
                            bank_code=destination.bank_code, account_number=destination.account_number,
                            account_name=destination.account_name, narration=f"PaySplit: {rule.name}"[:100],
                            status=TransferStatus.PENDING, reserve_entry_id=entry.id))
            item.status = ItemStatus.PENDING
        item.allocated, item.journal_entry_id = money.amount, entry.id
        allocated += money.amount
    execution.total_allocated = allocated
    execution.remaining = execution.available_amount - allocated
    refresh_status(execution)


def _notify(db: Session, user: User, execution: SplitExecution) -> None:
    if not execution.items:
        return
    money = lambda amount: Money(amount, execution.currency)  # noqa: E731
    lines = [f"{i.rule_name}: {money(i.allocated).format()} to {i.destination_name or i.destination_type}"
             + ("" if i.status != ItemStatus.SKIPPED else f" (skipped: {i.reason})") for i in execution.items]
    notify.record(db, user, "split_executed", f"split_executed:{execution.id}",
                  notify.split_executed(user, execution.status, money(execution.total_allocated),
                                        money(execution.remaining), lines),
                  split_execution_id=execution.id, status=execution.status)
    skipped = [i.rule_name for i in execution.items if i.reason == split_engine.SkipReason.INSUFFICIENT_FUNDS]
    if skipped:
        notify.record(db, user, "insufficient_funds", f"insufficient_funds:{execution.id}",
                      notify.insufficient_funds(user, skipped, money(execution.remaining)),
                      split_execution_id=execution.id, rules=skipped)


def _create(db: Session, user: User, execution: SplitExecution) -> bool:
    try:
        with db.begin_nested():
            db.add(execution)
            db.flush()
    except IntegrityError:
        return False
    return True


def run_for_payment(db: Session, payment: IncomingPayment) -> SplitExecution | None:
    """Automatic split of one pay-in. At most one per payment and one per pay cycle; replays return None."""
    user = db.get(User, payment.user_id)
    balance = _locked_salary_balance(db, user, payment.currency)
    cycle = pay_cycle(user, payment.confirmed_at)
    if db.scalar(select(SplitExecution.id).where(
            SplitExecution.user_id == user.id, SplitExecution.trigger == SplitTrigger.AUTO,
            (SplitExecution.incoming_payment_id == payment.id) | (SplitExecution.pay_cycle == cycle))):
        db.rollback()
        return None
    rules = rule_service.active_rules(db, user)
    available = min(payment.amount, balance)
    execution = SplitExecution(reference=f"spl_{uuid.uuid4().hex[:20]}", user_id=user.id, trigger=SplitTrigger.AUTO,
                               incoming_payment_id=payment.id, pay_cycle=cycle, currency=payment.currency,
                               salary_amount=payment.amount, available_amount=available)
    if not _create(db, user, execution):
        db.rollback()
        return None
    plan = split_engine.plan_split(payment.amount, available, [rule_service.spec(r) for r in rules])
    _apply(db, user, execution, rules, plan)
    _notify(db, user, execution)
    audit(db, "split.executed", None, user.id, execution_id=str(execution.id), trigger=SplitTrigger.AUTO,
          status=execution.status, total_allocated=execution.total_allocated)
    db.commit()
    return execution


def preview_now(db: Session, user: User) -> split_engine.SplitPlan:
    available = unallocated(db, user)
    return split_engine.plan_split(available, available,
                                   [rule_service.spec(r) for r in rule_service.active_rules(db, user)])


def run_now(db: Session, user: User, idempotency_key: str) -> tuple[SplitExecution, bool]:
    """Manual split of whatever salary is still unallocated. Returns (execution, created)."""
    def existing() -> SplitExecution | None:
        return db.scalar(select(SplitExecution).where(SplitExecution.user_id == user.id,
                                                      SplitExecution.idempotency_key == idempotency_key))

    if found := existing():
        return found, False
    available = _locked_salary_balance(db, user, DEFAULT_CURRENCY)
    if found := existing():  # a concurrent request with this key finished while we waited for the lock
        db.rollback()
        return found, False
    rules = rule_service.active_rules(db, user)
    if not rules:
        raise AppError(422, "NO_ACTIVE_RULES", "Activate at least one split rule first.")
    if available <= 0:
        raise AppError(422, "NO_UNALLOCATED_FUNDS", "There's no unallocated salary to split.")
    execution = SplitExecution(reference=f"spl_{uuid.uuid4().hex[:20]}", user_id=user.id,
                               trigger=SplitTrigger.MANUAL, idempotency_key=idempotency_key,
                               pay_cycle=pay_cycle(user, utcnow()), currency=DEFAULT_CURRENCY,
                               salary_amount=available, available_amount=available)
    if not _create(db, user, execution):
        db.rollback()
        return existing(), False
    plan = split_engine.plan_split(available, available, [rule_service.spec(r) for r in rules])
    _apply(db, user, execution, rules, plan)
    _notify(db, user, execution)
    audit(db, "split.executed", None, user.id, execution_id=str(execution.id), trigger=SplitTrigger.MANUAL,
          status=execution.status, total_allocated=execution.total_allocated)
    db.commit()
    return execution, True


def get(db: Session, user: User, execution_id: uuid.UUID) -> SplitExecution:
    execution = db.scalar(select(SplitExecution).where(SplitExecution.id == execution_id,
                                                       SplitExecution.user_id == user.id)
                          .options(selectinload(SplitExecution.items).selectinload(SplitExecutionItem.transfer)))
    if execution is None:
        raise AppError(404, "SPLIT_NOT_FOUND", "Split not found.")
    return execution


def list_executions(db: Session, user: User, status: str | None, trigger: str | None, page: int,
                    page_size: int) -> tuple[list[SplitExecution], int]:
    query = select(SplitExecution).where(SplitExecution.user_id == user.id)
    if status:
        query = query.where(SplitExecution.status == status)
    if trigger:
        query = query.where(SplitExecution.trigger == trigger)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(query.options(selectinload(SplitExecution.items))
                      .order_by(SplitExecution.created_at.desc(), SplitExecution.id)
                      .offset((page - 1) * page_size).limit(page_size))
    return list(rows), total
