from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import func, select

from app.api.schemas.me import OnboardingStep, build_checklist
from app.api.schemas.money import MoneyResponse
from app.api.schemas.salary import SalaryAccountResponse
from app.api.schemas.splits import SplitResponse
from app.api.schemas.transactions import TransactionResponse
from app.api.schemas.wallets import WalletResponse
from app.core.deps import CurrentUser, DbSession
from app.db.models import IncomingPayment, KycStatus, SplitExecution, Wallet
from app.domain.money import Money
from app.domain.salary import next_salary_date
from app.services import (
    kyc_service,
    ledger_service,
    rule_service,
    salary_service,
    split_service,
    transaction_service,
    wallet_service,
)
from app.services.transaction_service import Filters

router = APIRouter(tags=["dashboard"])
CURRENCY = "NGN"


class PeriodTotals(BaseModel):
    pay_cycle: str
    salary_received: MoneyResponse
    total_allocated: MoneyResponse


class DashboardResponse(BaseModel):
    salary_account: SalaryAccountResponse | None
    period: PeriodTotals
    total_wallet_balance: MoneyResponse
    remaining_salary: MoneyResponse
    pending_transfers: MoneyResponse
    next_salary_date: str | None
    next_split_date: str | None
    active_rules: int
    can_run_now: bool
    run_now_blocked_reason: str | None
    setup_prompts: list[OnboardingStep]
    wallets: list[WalletResponse]
    recent_splits: list[SplitResponse]
    recent_transactions: list[TransactionResponse]


@router.get("/dashboard", response_model=DashboardResponse)
def dashboard(user: CurrentUser, db: DbSession) -> DashboardResponse:
    """Everything the home screen needs in one call. Period totals cover the current month in your timezone."""
    m = lambda amount: MoneyResponse.of(Money(amount, CURRENCY))  # noqa: E731
    now = datetime.now(ZoneInfo(user.timezone))
    cycle = split_service.pay_cycle(user, now)
    start, _ = transaction_service.local_bounds(user, now.date().replace(day=1), None)
    account = salary_service.get(db, user)
    kyc = kyc_service.status_of(db, user)
    salary = ledger_service.salary_account(db, user.id, CURRENCY)
    remaining = ledger_service.balance(db, salary).amount
    pending = ledger_service.balance(db, ledger_service.payable_account(db, user.id, CURRENCY)).amount
    received = db.scalar(select(func.coalesce(func.sum(IncomingPayment.amount), 0)).where(
        IncomingPayment.user_id == user.id, IncomingPayment.currency == CURRENCY,
        IncomingPayment.confirmed_at >= start)) or 0
    allocated = db.scalar(select(func.coalesce(func.sum(SplitExecution.total_allocated), 0)).where(
        SplitExecution.user_id == user.id, SplitExecution.currency == CURRENCY,
        SplitExecution.pay_cycle == cycle)) or 0
    wallets = [WalletResponse.build(w, wallet_service.stats(db, w).balance) for w in db.scalars(
        select(Wallet).where(Wallet.user_id == user.id, Wallet.deleted_at.is_(None)).order_by(Wallet.created_at))]
    rules = rule_service.active_rules(db, user)
    blocked = (None if kyc == KycStatus.APPROVED else "kyc_required") or (
        None if rules else "no_active_rules") or (None if remaining > 0 else "no_unallocated_funds")
    next_date = (next_salary_date(user.expected_salary_day, now.date()).isoformat()
                 if user.expected_salary_day else None)
    checklist = build_checklist(user, kyc, salary_service.is_active(db, user), wallet_service.has_wallet(db, user),
                                bool(rules))
    splits, _ = split_service.list_executions(db, user, None, None, 1, 5)
    recent, _ = transaction_service.list_transactions(db, user, Filters(), None, 10)
    db.commit()
    return DashboardResponse(
        salary_account=SalaryAccountResponse.of(account, Money(remaining, CURRENCY)) if account else None,
        period=PeriodTotals(pay_cycle=cycle, salary_received=m(received), total_allocated=m(allocated)),
        total_wallet_balance=m(sum(w.balance.amount for w in wallets if w.currency == CURRENCY)),
        remaining_salary=m(remaining), pending_transfers=m(pending), next_salary_date=next_date,
        # Splits run when the salary actually lands, so the next split is expected on the next salary date.
        next_split_date=next_date if rules else None, active_rules=len(rules), can_run_now=blocked is None,
        run_now_blocked_reason=blocked, setup_prompts=[s for s in checklist.steps if not s.complete],
        wallets=wallets, recent_splits=[SplitResponse.of(e) for e in splits],
        recent_transactions=[TransactionResponse.of(t) for t in recent])
