import uuid

from fastapi import APIRouter, Response

from app.api.schemas.common import Page, PageNumber, PageSize
from app.api.schemas.money import MoneyResponse
from app.api.schemas.wallets import (
    ActivityResponse,
    MoveToSalaryRequest,
    MoveToSalaryResponse,
    WalletCreateRequest,
    WalletDetailResponse,
    WalletResponse,
    WalletUpdateRequest,
)
from app.core.errors import AppError
from app.core.deps import Client, CurrentUser, DbSession, KycApprovedUser
from app.db.models import WalletCategory
from app.api.schemas.rules import SplitRuleBrief
from app.db.models import DestinationType
from app.services import ledger_service, rule_service, wallet_service

router = APIRouter(prefix="/wallets", tags=["wallets"])


def _detail(db, user, wallet) -> WalletDetailResponse:
    recent, _ = wallet_service.activity(db, wallet, 1, 10)
    rule = rule_service.for_destination(db, user, DestinationType.WALLET, wallet.id)
    return WalletDetailResponse.detail(wallet, wallet_service.stats(db, wallet), recent, rule)


@router.post("", response_model=WalletDetailResponse, status_code=201)
def create_wallet(body: WalletCreateRequest, user: KycApprovedUser, db: DbSession, client: Client):
    wallet = wallet_service.create(db, user, body.name, body.category, body.currency, body.target_amount, client)
    return _detail(db, user, wallet)


@router.get("", response_model=Page[WalletResponse])
def list_wallets(user: CurrentUser, db: DbSession, category: WalletCategory | None = None, page: PageNumber = 1,
                 page_size: PageSize = 20):
    wallets, total = wallet_service.list_wallets(db, user, category, page, page_size)
    items = [WalletResponse.build(w, wallet_service.stats(db, w).balance) for w in wallets]
    return Page(items=items, total=total, page=page, page_size=page_size)


@router.get("/{wallet_id}", response_model=WalletDetailResponse)
def get_wallet(wallet_id: uuid.UUID, user: CurrentUser, db: DbSession):
    return _detail(db, user, wallet_service.get(db, user, wallet_id))


@router.patch("/{wallet_id}", response_model=WalletDetailResponse)
def update_wallet(wallet_id: uuid.UUID, body: WalletUpdateRequest, user: KycApprovedUser, db: DbSession,
                  client: Client):
    wallet = wallet_service.get(db, user, wallet_id)
    wallet = wallet_service.update(db, user, wallet, body.model_dump(exclude_unset=True), client)
    return _detail(db, user, wallet)


@router.delete("/{wallet_id}", status_code=204)
def delete_wallet(wallet_id: uuid.UUID, user: KycApprovedUser, db: DbSession, client: Client) -> Response:
    wallet_service.delete(db, user, wallet_service.get(db, user, wallet_id), client)
    return Response(status_code=204)


@router.get("/{wallet_id}/transactions", response_model=Page[ActivityResponse])
def wallet_transactions(wallet_id: uuid.UUID, user: CurrentUser, db: DbSession, page: PageNumber = 1,
                        page_size: PageSize = 20):
    items, total = wallet_service.activity(db, wallet_service.get(db, user, wallet_id), page, page_size)
    return Page(items=[ActivityResponse.of(a) for a in items], total=total, page=page, page_size=page_size)


@router.post("/{wallet_id}/move-to-salary", response_model=MoveToSalaryResponse)
def move_to_salary(wallet_id: uuid.UUID, body: MoveToSalaryRequest, user: KycApprovedUser, db: DbSession,
                   client: Client):
    """Moves money from the wallet back to the salary balance. Reusing idempotency_key replays the same move."""
    wallet = wallet_service.get(db, user, wallet_id)
    entry = wallet_service.move_to_salary(db, user, wallet, body.amount, body.idempotency_key, client)
    salary = ledger_service.balance(db, ledger_service.salary_account(db, user.id, wallet.currency))
    return MoveToSalaryResponse(entry_id=entry.id,
                                wallet_balance=MoneyResponse.of(wallet_service.stats(db, wallet).balance),
                                salary_balance=MoneyResponse.of(salary))


@router.get("/{wallet_id}/rule", response_model=SplitRuleBrief)
def wallet_rule(wallet_id: uuid.UUID, user: CurrentUser, db: DbSession):
    wallet = wallet_service.get(db, user, wallet_id)
    rule = rule_service.for_destination(db, user, DestinationType.WALLET, wallet.id)
    if rule is None:
        raise AppError(404, "RULE_NOT_FOUND", "This wallet has no split rule.")
    return SplitRuleBrief.of(rule)
