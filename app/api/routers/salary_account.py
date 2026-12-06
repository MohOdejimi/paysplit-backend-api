from fastapi import APIRouter, Response

from app.api.schemas.salary import IncomingPaymentResponse, SalaryAccountRequest, SalaryAccountResponse
from app.core.deps import Client, CurrentUser, DbSession, KycApprovedUser, Payments
from app.core.errors import AppError
from app.core.rate_limit import MINUTE, limiter
from app.db.models import SalaryAccountStatus
from app.services import salary_service

router = APIRouter(prefix="/salary-account", tags=["salary account"])


@router.post("", response_model=SalaryAccountResponse, status_code=201)
def create_salary_account(body: SalaryAccountRequest, user: KycApprovedUser, db: DbSession, client: Client,
                          payments: Payments, response: Response) -> SalaryAccountResponse:
    """Issues the user's virtual account. Returns the existing one (200) if it is already active."""
    existing = salary_service.get(db, user)
    if existing and existing.status == SalaryAccountStatus.ACTIVE:
        response.status_code = 200
    else:
        limiter.hit(f"salary-account:user:{user.id}", 5, 60 * MINUTE)
    account = salary_service.provision(db, user, payments, body.nin, client)
    return SalaryAccountResponse.of(account, salary_service.balance(db, account))


@router.get("", response_model=SalaryAccountResponse)
def get_salary_account(user: CurrentUser, db: DbSession) -> SalaryAccountResponse:
    account = salary_service.get(db, user)
    if account is None:
        raise AppError(404, "SALARY_ACCOUNT_NOT_FOUND", "You don't have a salary account yet.")
    return SalaryAccountResponse.of(account, salary_service.balance(db, account))


@router.get("/payments", response_model=list[IncomingPaymentResponse])
def list_payments(user: CurrentUser, db: DbSession) -> list[IncomingPaymentResponse]:
    return [IncomingPaymentResponse.of(p) for p in salary_service.payments(db, user)]
