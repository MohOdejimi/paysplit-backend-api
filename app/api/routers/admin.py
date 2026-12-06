import uuid

from fastapi import APIRouter, BackgroundTasks

from app.api.routers.auth import _send, _tokens
from app.api.schemas.auth import LoginRequest, TokenResponse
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
from app.core.rate_limit import MINUTE, limiter
from app.jobs import tasks
from app.services import (
    auth_service,
    job_service,
    ledger_service,
    reconciliation_service,
    salary_service,
    transfer_service,
)
from app.services.auth_service import Outbox, normalize_email

router = APIRouter(prefix="/admin", tags=["admin"])


@router.post("/auth/login", response_model=TokenResponse)
def admin_login(body: LoginRequest, db: DbSession, client: Client, email: Email, background: BackgroundTasks):
    limiter.hit(f"admin-login:ip:{client.ip}", 10, 15 * MINUTE)
    limiter.hit(f"admin-login:email:{normalize_email(body.email)}", 5, 15 * MINUTE)
    outbox: Outbox = []
    pair = auth_service.login(db, body.email, body.password, client, outbox, audience="admin")
    _send(background, email, outbox)
    return _tokens(pair)


@router.get("/me", response_model=MeResponse)
def admin_me(ctx: AdminCtx) -> MeResponse:
    return MeResponse.from_user(ctx.user)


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
