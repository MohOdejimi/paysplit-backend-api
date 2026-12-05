from fastapi import APIRouter, BackgroundTasks

from app.api.routers.auth import _send, _tokens
from app.api.schemas.auth import LoginRequest, TokenResponse
from app.api.schemas.ledger import LedgerIntegrityResponse
from app.api.schemas.me import MeResponse
from app.core.deps import AdminCtx, Client, DbSession, Email
from app.core.rate_limit import MINUTE, limiter
from app.services import auth_service, ledger_service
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
