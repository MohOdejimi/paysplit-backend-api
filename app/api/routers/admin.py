import uuid
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Query

from app.api.routers.auth import GENERIC_FORGOT, _send, _tokens
from app.api.schemas.admin import (
    AdminKyc,
    AdminPayinRequest,
    AdminPayinResponse,
    AdminProfileUpdate,
    AdminUserDetail,
    AdminUserSummary,
    OverviewResponse,
)
from app.api.schemas.auth import EmailRequest, LoginRequest, MessageResponse, ResetPasswordRequest, TokenResponse
from app.api.schemas.beneficiaries import BeneficiaryResponse
from app.api.schemas.rules import SplitRuleResponse
from app.api.schemas.salary import SalaryAccountResponse
from app.api.schemas.splits import SplitDetailResponse, SplitResponse
from app.api.schemas.wallets import WalletResponse
from app.api.schemas.jobs import JobResult, JobRunResponse
from app.api.schemas.ledger import LedgerIntegrityResponse
from app.api.schemas.me import MeResponse
from app.api.schemas.money import MoneyResponse
from app.api.schemas.common import Page, PageNumber, PageSize
from app.api.schemas.salary import IncomingPaymentResponse, SimulatePayinRequest, SimulatePayinResponse
from app.api.schemas.transfers import (
    JobReport,
    ReconciliationIssueResponse,
    ResolveIssueRequest,
    SimulateTransferRequest,
    SimulateTransferResponse,
    TransferDetailResponse,
)
from app.core.config import settings
from app.core.errors import AppError
from app.core.deps import AdminCtx, Client, DbSession, Email, Payments, SessionFactory
from app.core.rate_limit import HOUR, MINUTE, limiter
from app.db.models import UserRole
from app.domain.kyc import KycStatus
from app.jobs import tasks
from app.services import (
    admin_service,
    auth_service,
    job_service,
    ledger_service,
    reconciliation_service,
    rule_service,
    salary_service,
    split_service,
    transaction_service,
    transfer_service,
    wallet_service,
)
from app.services.auth_service import Outbox, normalize_email
from app.services.kyc_service import status_of as kyc_service_status

router = APIRouter(prefix="/admin", tags=["admin"])


@router.post("/auth/login", response_model=TokenResponse)
def admin_login(body: LoginRequest, db: DbSession, client: Client, email: Email, background: BackgroundTasks):
    limiter.hit(f"admin-login:ip:{client.ip}", 10, 15 * MINUTE)
    limiter.hit(f"admin-login:email:{normalize_email(body.email)}", 5, 15 * MINUTE)
    outbox: Outbox = []
    pair = auth_service.login(db, body.email, body.password, client, outbox, audience="admin")
    _send(background, email, outbox)
    return _tokens(pair)


@router.post("/auth/password/forgot", status_code=202, response_model=MessageResponse)
def admin_forgot_password(body: EmailRequest, db: DbSession, client: Client, email: Email,
                          background: BackgroundTasks):
    """Same flow as /auth/password/forgot, but only admin accounts get a code."""
    limiter.hit(f"forgot:ip:{client.ip}", 10, HOUR)
    limiter.hit(f"forgot:email:{normalize_email(body.email)}", 3, 15 * MINUTE)
    user = auth_service.get_user_by_email(db, body.email)
    outbox: Outbox = []
    if user is not None and user.role == UserRole.ADMIN:
        auth_service.forgot_password(db, body.email, client, outbox)
    _send(background, email, outbox)
    return MessageResponse(message=GENERIC_FORGOT)


@router.post("/auth/password/reset", response_model=MessageResponse)
def admin_reset_password(body: ResetPasswordRequest, db: DbSession, client: Client, email: Email,
                         background: BackgroundTasks):
    limiter.hit(f"reset:ip:{client.ip}", 20, 15 * MINUTE)
    limiter.hit(f"reset:email:{normalize_email(body.email)}", 10, 15 * MINUTE)
    user = auth_service.get_user_by_email(db, body.email)
    if user is None or user.role != UserRole.ADMIN:
        raise auth_service.INVALID_CODE
    outbox: Outbox = []
    auth_service.reset_password(db, body.email, body.code, body.new_password, client, outbox)
    _send(background, email, outbox)
    return MessageResponse(message="Password reset. Sign in with your new password.")


@router.get("/me", response_model=MeResponse)
def admin_me(ctx: AdminCtx) -> MeResponse:
    return MeResponse.from_user(ctx.user)


@router.patch("/me", response_model=MeResponse)
def update_admin_me(body: AdminProfileUpdate, ctx: AdminCtx, db: DbSession, client: Client) -> MeResponse:
    changes = body.model_dump(exclude_none=True)
    for field, value in changes.items():
        setattr(ctx.user, field, value)
    auth_service.audit(db, "admin.profile_updated", client, ctx.user.id, fields=sorted(changes))
    db.commit()
    return MeResponse.from_user(ctx.user)


@router.get("/overview", response_model=OverviewResponse)
def overview(ctx: AdminCtx, db: DbSession) -> OverviewResponse:
    return OverviewResponse(**admin_service.overview(db))


@router.get("/users", response_model=Page[AdminUserSummary])
def list_users(ctx: AdminCtx, db: DbSession, q: Annotated[str | None, Query(min_length=2, max_length=100)] = None,
               kyc_status: KycStatus | None = None, page: PageNumber = 1, page_size: PageSize = 20):
    """Customers (not admins), newest first, with whether each can receive a pay-in and why not."""
    rows, total = admin_service.list_users(db, q, kyc_status, page, page_size)
    items = [AdminUserSummary.of(u, kyc, a.status if a else None, admin_service.payin_eligibility(u, kyc, a))
             for u, kyc, a in rows]
    return Page(items=items, total=total, page=page, page_size=page_size)


@router.get("/users/{user_id}", response_model=AdminUserDetail)
def get_user(user_id: uuid.UUID, ctx: AdminCtx, db: DbSession, client: Client) -> AdminUserDetail:
    user = admin_service.get_user(db, user_id)
    d = admin_service.user_detail(db, user)
    kyc = d["kyc"].status if d["kyc"] else KycStatus.NOT_STARTED
    account = d["salary_account"]
    summary = AdminUserSummary.of(user, kyc, account.status if account else None,
                                  admin_service.payin_eligibility(user, kyc, account))
    auth_service.audit(db, "admin.user_viewed", client, ctx.user.id, target_user=str(user.id))
    detail = AdminUserDetail(
        **summary.model_dump(), phone=user.phone, country=user.country, timezone=user.timezone,
        expected_salary_day=user.expected_salary_day, kyc=AdminKyc.of(d["kyc"]) if d["kyc"] else None,
        salary_account=SalaryAccountResponse.of(account, salary_service.balance(db, account)) if account else None,
        wallets=[WalletResponse.build(w, wallet_service.stats(db, w).balance) for w in d["wallets"]],
        beneficiaries=[BeneficiaryResponse.of(b) for b in d["beneficiaries"]],
        rules=[SplitRuleResponse.build(r, rule_service.destination_label(db, r)) for r in d["rules"]],
        recent_splits=[SplitResponse.of(e) for e in d["executions"]])
    db.commit()
    return detail


@router.get("/salary-transactions", response_model=Page[IncomingPaymentResponse])
def salary_transactions(ctx: AdminCtx, db: DbSession, user_id: uuid.UUID | None = None,
                        source: Literal["webhook", "simulated"] | None = None,
                        from_: Annotated[date | None, Query(alias="from")] = None, to: date | None = None,
                        page: PageNumber = 1, page_size: PageSize = 20):
    """Confirmed salary pay-ins across all users. Dates are inclusive days in Africa/Lagos."""
    start, end = transaction_service.local_bounds(ctx.user, from_, to)
    items, total = admin_service.salary_transactions(db, user_id, source, start, end, page, page_size)
    return Page(items=[IncomingPaymentResponse.of(p) for p in items], total=total, page=page, page_size=page_size)


@router.post("/payins", response_model=AdminPayinResponse, status_code=201)
def create_payin(body: AdminPayinRequest, ctx: AdminCtx, db: DbSession, client: Client, payments: Payments,
                 background: BackgroundTasks, factory: SessionFactory) -> AdminPayinResponse:
    """Test mode only. Credits an eligible user's salary account with a synthetic `charge.completed`, sent through
    the same pipeline as a real Flutterwave webhook (event store, dedupe, ledger, automatic split, transfers).
    Flutterwave's sandbox has no way to fund a virtual account, so only the provider's verify call is skipped."""
    if not settings.simulated_payins_allowed:
        raise AppError(403, "SIMULATION_DISABLED", "Simulated pay-ins need a Flutterwave test key.")
    user = admin_service.get_user(db, body.user_id)
    account = salary_service.get(db, user)
    eligibility = admin_service.payin_eligibility(user, kyc_service_status(db, user), account)
    if not eligibility.eligible:
        raise AppError(409, "USER_NOT_ELIGIBLE", "This user can't receive a pay-in yet.",
                       details={"reason": eligibility.reason})
    outcome = salary_service.simulate_payin(db, user, body.amount, account.currency, None, body.payer_name)
    auth_service.audit(db, "admin.payin_created", client, ctx.user.id, target_user=str(user.id),
                       amount=body.amount, currency=account.currency, outcome=outcome.status,
                       payment_id=str(outcome.payment.id) if outcome.payment else None)
    db.commit()
    transfer_service.schedule(background, factory, payments, outcome.split)
    split = split_service.get(db, user, outcome.split.id) if outcome.split else None
    return AdminPayinResponse(outcome=outcome.status,
                              payment=IncomingPaymentResponse.of(outcome.payment) if outcome.payment else None,
                              split=SplitDetailResponse.of(split) if split else None)


@router.get("/payins", response_model=Page[IncomingPaymentResponse])
def list_payins(ctx: AdminCtx, db: DbSession, user_id: uuid.UUID | None = None, page: PageNumber = 1,
                page_size: PageSize = 20):
    """Pay-ins created by admins (simulated)."""
    items, total = admin_service.salary_transactions(db, user_id, "simulated", None, None, page, page_size)
    return Page(items=[IncomingPaymentResponse.of(p) for p in items], total=total, page=page, page_size=page_size)


@router.get("/payins/{payment_id}", response_model=AdminPayinResponse)
def get_payin(payment_id: uuid.UUID, ctx: AdminCtx, db: DbSession) -> AdminPayinResponse:
    payment, split = admin_service.payment(db, payment_id)
    return AdminPayinResponse(outcome="recorded", payment=IncomingPaymentResponse.of(payment),
                              split=SplitDetailResponse.of(split) if split else None)


@router.get("/ledger/integrity", response_model=LedgerIntegrityResponse)
def ledger_integrity(ctx: AdminCtx, db: DbSession) -> LedgerIntegrityResponse:
    """Cached balances vs SUM(postings), per-entry balance, and per-currency zero-sum."""
    report = ledger_service.verify(db)
    return LedgerIntegrityResponse(ok=report.ok, accounts_checked=report.accounts_checked,
                                   entries_checked=report.entries_checked,
                                   balance_mismatches=report.balance_mismatches,
                                   unbalanced_entries=report.unbalanced_entries,
                                   totals_by_currency=report.totals_by_currency)


@router.post("/payins/simulate", response_model=SimulatePayinResponse)
def simulate_payin(body: SimulatePayinRequest, ctx: AdminCtx, db: DbSession, client: Client, payments: Payments,
                   background: BackgroundTasks, factory: SessionFactory) -> SimulatePayinResponse:
    """Test mode only: credits a salary account through the same pipeline as a verified charge.completed."""
    if not settings.simulated_payins_allowed:
        raise AppError(403, "SIMULATION_DISABLED", "Simulated pay-ins need a Flutterwave test key.")
    user = auth_service.get_user_by_email(db, body.email)
    if user is None:
        raise AppError(404, "USER_NOT_FOUND", "No user with that email.")
    outcome = salary_service.simulate_payin(db, user, body.amount, body.currency, body.transaction_id,
                                            body.payer_name)
    auth_service.audit(db, "admin.payin_simulated", client, ctx.user.id, target_user=str(user.id),
                       amount=body.amount, currency=body.currency, outcome=outcome.status)
    db.commit()
    transfer_service.schedule(background, factory, payments, outcome.split)
    account = salary_service.get(db, user)
    return SimulatePayinResponse(
        outcome=outcome.status,
        payment=IncomingPaymentResponse.of(outcome.payment) if outcome.payment else None,
        salary_balance=MoneyResponse.of(salary_service.balance(db, account)),
        split_execution_id=outcome.split.id if outcome.split else None,
        split_status=outcome.split.status if outcome.split else None,
    )


@router.post("/transfers/process", response_model=JobReport)
def process_transfers(ctx: AdminCtx, db: DbSession, payments: Payments) -> JobReport:
    """Sends pending transfers and retries the ones whose backoff has passed."""
    return JobReport(counts=transfer_service.process_due(db, payments))


@router.get("/transfers/{transfer_id}", response_model=TransferDetailResponse)
def get_transfer(transfer_id: uuid.UUID, ctx: AdminCtx, db: DbSession):
    return TransferDetailResponse.of(transfer_service.get(db, None, transfer_id))


@router.post("/transfers/{transfer_id}/simulate", response_model=SimulateTransferResponse)
def simulate_transfer(transfer_id: uuid.UUID, body: SimulateTransferRequest, ctx: AdminCtx, db: DbSession,
                      client: Client) -> SimulateTransferResponse:
    """Test mode only: settles, fails or reverses a transfer as if the provider's webhook had arrived."""
    if not settings.simulated_payins_allowed:
        raise AppError(403, "SIMULATION_DISABLED", "Simulated transfer outcomes need a Flutterwave test key.")
    _, changed = transfer_service.simulate(db, transfer_id, body.outcome)
    auth_service.audit(db, "admin.transfer_simulated", client, ctx.user.id, transfer_id=str(transfer_id),
                       outcome=body.outcome, changed=changed)
    db.commit()
    return SimulateTransferResponse(changed=changed, transfer=TransferDetailResponse.of(
        transfer_service.get(db, None, transfer_id)))


@router.post("/reconciliation/run", response_model=JobReport)
def run_reconciliation(ctx: AdminCtx, db: DbSession, payments: Payments) -> JobReport:
    """Checks stale and recently finished transfers and today's pay-ins against the provider."""
    return JobReport(counts=reconciliation_service.run(db, payments))


@router.get("/reconciliation", response_model=Page[ReconciliationIssueResponse])
def reconciliation_issues(ctx: AdminCtx, db: DbSession, resolved: bool | None = False, page: PageNumber = 1,
                          page_size: PageSize = 20):
    rows, total = reconciliation_service.issues(db, resolved, page, page_size)
    return Page(items=[ReconciliationIssueResponse.of(i) for i in rows], total=total, page=page, page_size=page_size)


@router.post("/reconciliation/{issue_id}/resolve", response_model=ReconciliationIssueResponse)
def resolve_issue(issue_id: uuid.UUID, body: ResolveIssueRequest, ctx: AdminCtx, db: DbSession, client: Client):
    issue = reconciliation_service.resolve(db, issue_id, ctx.user.id, body.note)
    auth_service.audit(db, "admin.reconciliation_resolved", client, ctx.user.id, issue_id=str(issue_id))
    db.commit()
    return ReconciliationIssueResponse.of(issue)


@router.post("/jobs/{name}/run", response_model=JobResult)
def run_job(name: str, ctx: AdminCtx, db: DbSession, payments: Payments, email: Email, client: Client) -> JobResult:
    """Runs a scheduled job now, outside the cron's period. Per-user emails still go out only once."""
    outcome = tasks.run(db, name, payments, email, trigger="admin")
    auth_service.audit(db, "admin.job_run", client, ctx.user.id, job=name, status=outcome.status)
    db.commit()
    return JobResult.of(outcome)


@router.get("/jobs", response_model=Page[JobRunResponse])
def job_runs(ctx: AdminCtx, db: DbSession, job: str | None = None, page: PageNumber = 1, page_size: PageSize = 20):
    """Recent runs of the scheduled jobs, newest first."""
    rows, total = job_service.list_runs(db, job, page, page_size)
    return Page(items=[JobRunResponse.of(r) for r in rows], total=total, page=page, page_size=page_size)
