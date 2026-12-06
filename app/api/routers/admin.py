from fastapi import APIRouter, BackgroundTasks

from app.api.routers.auth import _send, _tokens
from app.api.schemas.auth import LoginRequest, TokenResponse
from app.api.schemas.ledger import LedgerIntegrityResponse
from app.api.schemas.me import MeResponse
from app.api.schemas.money import MoneyResponse
from app.api.schemas.salary import IncomingPaymentResponse, SimulatePayinRequest, SimulatePayinResponse
from app.core.config import settings
from app.core.errors import AppError
from app.core.deps import AdminCtx, Client, DbSession, Email
from app.core.rate_limit import MINUTE, limiter
from app.services import auth_service, ledger_service, salary_service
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
def simulate_payin(body: SimulatePayinRequest, ctx: AdminCtx, db: DbSession, client: Client) -> SimulatePayinResponse:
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
    account = salary_service.get(db, user)
    return SimulatePayinResponse(
        outcome=outcome.status,
        payment=IncomingPaymentResponse.of(outcome.payment) if outcome.payment else None,
        salary_balance=MoneyResponse.of(salary_service.balance(db, account)),
        split_execution_id=outcome.split.id if outcome.split else None,
        split_status=outcome.split.status if outcome.split else None,
    )
