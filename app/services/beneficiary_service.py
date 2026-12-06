import threading
import time
import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import ClientInfo
from app.core.errors import AppError
from app.db.base import utcnow
from app.db.models import Beneficiary, User
from app.providers.payments import PaymentRouter
from app.providers.ports import Bank, PaymentError, PaymentProvider, ResolvedAccount
from app.services.auth_service import audit

BANKS_TTL_SECONDS = 24 * 3600
_banks_cache: dict[str, tuple[float, list[Bank]]] = {}
_banks_lock = threading.Lock()


def _provider_error(exc: PaymentError) -> AppError:
    if exc.retryable:
        return AppError(503, "PAYMENT_PROVIDER_UNAVAILABLE", "Couldn't reach the bank partner. Try again shortly.")
    return AppError(422, "ACCOUNT_RESOLUTION_FAILED", "We couldn't find that account. Check the bank and number.")


def banks(provider: PaymentProvider) -> list[Bank]:
    now = time.monotonic()
    with _banks_lock:
        cached = _banks_cache.get(provider.name)
    if cached and now - cached[0] < BANKS_TTL_SECONDS:
        return cached[1]
    try:
        fresh = provider.list_banks()
    except PaymentError as exc:
        if cached:  # stale beats nothing
            return cached[1]
        raise _provider_error(exc)
    with _banks_lock:
        _banks_cache[provider.name] = (now, fresh)
    return fresh


def clear_bank_cache() -> None:
    with _banks_lock:
        _banks_cache.clear()


def _bank(provider: PaymentProvider, code: str) -> Bank:
    bank = next((b for b in banks(provider) if b.code == code), None)
    if bank is None:
        raise AppError(422, "BANK_UNKNOWN", "Unknown bank code. Pick one from GET /banks.")
    return bank


def resolve(router: PaymentRouter, user: User, bank_code: str, account_number: str) -> tuple[Bank, ResolvedAccount]:
    provider = router.for_country(user.country)
    bank = _bank(provider, bank_code)
    try:
        return bank, provider.resolve_account(bank.code, account_number)
    except PaymentError as exc:
        raise _provider_error(exc)


def get(db: Session, user: User, beneficiary_id: uuid.UUID) -> Beneficiary:
    beneficiary = db.scalar(select(Beneficiary).where(
        Beneficiary.id == beneficiary_id, Beneficiary.user_id == user.id, Beneficiary.deleted_at.is_(None)))
    if beneficiary is None:
        raise AppError(404, "BENEFICIARY_NOT_FOUND", "Beneficiary not found.")
    return beneficiary


def _apply_resolution(b: Beneficiary, bank: Bank, resolved: ResolvedAccount) -> None:
    b.bank_code, b.bank_name = bank.code, bank.name
    b.account_number, b.account_name = resolved.account_number, resolved.account_name
    b.name_verified = not resolved.simulated
    b.resolved_at = utcnow()


def _save(db: Session) -> None:
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise AppError(409, "BENEFICIARY_EXISTS", "You already saved this account.")


def create(db: Session, user: User, router: PaymentRouter, bank_code: str, account_number: str,
           nickname: str | None, category: str, client: ClientInfo) -> Beneficiary:
    bank, resolved = resolve(router, user, bank_code, account_number)
    beneficiary = Beneficiary(user_id=user.id, nickname=nickname, category=category,
                              currency=router.for_country(user.country).currency)
    _apply_resolution(beneficiary, bank, resolved)
    db.add(beneficiary)
    _save(db)
    audit(db, "beneficiary.created", client, user.id, beneficiary_id=str(beneficiary.id))
    db.commit()
    return beneficiary


def list_beneficiaries(db: Session, user: User, category: str | None, q: str | None, page: int,
                       page_size: int) -> tuple[list[Beneficiary], int]:
    query = select(Beneficiary).where(Beneficiary.user_id == user.id, Beneficiary.deleted_at.is_(None))
    if category:
        query = query.where(Beneficiary.category == category)
    if q:
        like = f"%{q.lower()}%"
        query = query.where(or_(func.lower(Beneficiary.account_name).like(like),
                                func.lower(Beneficiary.nickname).like(like)))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    items = db.scalars(query.order_by(Beneficiary.created_at, Beneficiary.id)
                       .offset((page - 1) * page_size).limit(page_size))
    return list(items), total


def update(db: Session, user: User, router: PaymentRouter, beneficiary: Beneficiary, changes: dict,
           client: ClientInfo) -> Beneficiary:
    bank_code = changes.get("bank_code", beneficiary.bank_code)
    account_number = changes.get("account_number", beneficiary.account_number)
    if (bank_code, account_number) != (beneficiary.bank_code, beneficiary.account_number):
        bank, resolved = resolve(router, user, bank_code, account_number)
        _apply_resolution(beneficiary, bank, resolved)
    for field in ("nickname", "category"):
        if field in changes:
            setattr(beneficiary, field, changes[field])
    _save(db)
    audit(db, "beneficiary.updated", client, user.id, beneficiary_id=str(beneficiary.id), fields=sorted(changes))
    db.commit()
    return beneficiary


def delete(db: Session, user: User, beneficiary: Beneficiary, client: ClientInfo) -> None:
    from app.db.models import Transfer
    from app.db.models.transfer import IN_FLIGHT
    if db.scalar(select(Transfer.id).where(Transfer.beneficiary_id == beneficiary.id,
                                           Transfer.status.in_(IN_FLIGHT)).limit(1)):
        raise AppError(409, "BENEFICIARY_TRANSFER_IN_FLIGHT",
                       "A transfer to this beneficiary is still being processed.")
    if rule_id := linked_rule_id(db, "beneficiary", beneficiary.id):
        raise AppError(409, "BENEFICIARY_HAS_RULE", "Delete the split rule for this beneficiary first.",
                       {"rule_id": str(rule_id)})
    beneficiary.deleted_at = utcnow()
    audit(db, "beneficiary.deleted", client, user.id, beneficiary_id=str(beneficiary.id))
    db.commit()


def linked_rule_id(db: Session, destination_type: str, destination_id: uuid.UUID) -> uuid.UUID | None:
    from app.db.models import SplitRule
    return db.scalar(select(SplitRule.id).where(SplitRule.destination_type == destination_type,
                                                SplitRule.destination_id == destination_id,
                                                SplitRule.deleted_at.is_(None)))
