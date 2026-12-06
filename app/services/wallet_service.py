import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import ClientInfo
from app.core.errors import AppError
from app.db.base import utcnow
from app.db.models import EntryType, JournalEntry, LedgerAccount, Posting, User, Wallet
from app.domain.money import Money
from app.services import ledger_service
from app.services.auth_service import audit

_UNSET = object()


@dataclass(frozen=True)
class Activity:
    entry_id: uuid.UUID
    type: str
    amount: Money  # signed: + into the wallet, - out of it
    description: str | None
    created_at: datetime


@dataclass(frozen=True)
class WalletStats:
    balance: Money
    total_allocated: Money
    total_moved_back: Money


def _ledger(db: Session, wallet: Wallet) -> LedgerAccount:
    return ledger_service.wallet_account(db, wallet.user_id, wallet.id, wallet.currency)


def _name_taken(exc: IntegrityError) -> AppError:
    return AppError(409, "WALLET_NAME_TAKEN", "You already have a wallet with this name.")


def get(db: Session, user: User, wallet_id: uuid.UUID) -> Wallet:
    wallet = db.scalar(select(Wallet).where(Wallet.id == wallet_id, Wallet.user_id == user.id,
                                            Wallet.deleted_at.is_(None)))
    if wallet is None:
        raise AppError(404, "WALLET_NOT_FOUND", "Wallet not found.")
    return wallet


def has_wallet(db: Session, user: User) -> bool:
    return db.scalar(select(Wallet.id).where(Wallet.user_id == user.id, Wallet.deleted_at.is_(None)).limit(1)) is not None


def create(db: Session, user: User, name: str, category: str, currency: str, target_amount: int | None,
           client: ClientInfo) -> Wallet:
    wallet = Wallet(user_id=user.id, name=name, category=category, currency=currency, target_amount=target_amount)
    try:
        with db.begin_nested():
            db.add(wallet)
            db.flush()
    except IntegrityError as exc:
        raise _name_taken(exc)
    _ledger(db, wallet)
    audit(db, "wallet.created", client, user.id, wallet_id=str(wallet.id))
    db.commit()
    return wallet


def list_wallets(db: Session, user: User, category: str | None, page: int, page_size: int) -> tuple[list[Wallet], int]:
    query = select(Wallet).where(Wallet.user_id == user.id, Wallet.deleted_at.is_(None))
    if category:
        query = query.where(Wallet.category == category)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    items = db.scalars(query.order_by(Wallet.created_at, Wallet.id).offset((page - 1) * page_size).limit(page_size))
    return list(items), total


def update(db: Session, user: User, wallet: Wallet, changes: dict, client: ClientInfo) -> Wallet:
    for field in ("name", "category", "target_amount"):
        if field in changes:
            setattr(wallet, field, changes[field])
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError as exc:
        raise _name_taken(exc)
    audit(db, "wallet.updated", client, user.id, wallet_id=str(wallet.id), fields=sorted(changes))
    db.commit()
    return wallet


def delete(db: Session, user: User, wallet: Wallet, client: ClientInfo) -> None:
    balance = ledger_service.balance(db, _ledger(db, wallet))
    if balance.amount != 0:
        raise AppError(409, "WALLET_NOT_EMPTY", "Move the money out of this wallet before deleting it.",
                       {"balance": balance.amount, "currency": balance.currency})
    if rule_id := linked_rule_id(db, "wallet", wallet.id):
        raise AppError(409, "WALLET_HAS_RULE", "Delete the split rule for this wallet first.",
                       {"rule_id": str(rule_id)})
    wallet.deleted_at = utcnow()
    audit(db, "wallet.deleted", client, user.id, wallet_id=str(wallet.id))
    db.commit()


def stats(db: Session, wallet: Wallet) -> WalletStats:
    account = _ledger(db, wallet)
    totals = dict(db.execute(
        select(JournalEntry.type, func.coalesce(func.sum(Posting.amount), 0))
        .join(JournalEntry, JournalEntry.id == Posting.entry_id)
        .where(Posting.account_id == account.id)
        .group_by(JournalEntry.type)
    ).all())
    allocated = totals.get(EntryType.WALLET_ALLOCATION, 0)
    moved_back = -totals.get(EntryType.WALLET_TO_SALARY, 0)
    return WalletStats(balance=ledger_service.balance(db, account),
                       total_allocated=Money(allocated, wallet.currency),
                       total_moved_back=Money(moved_back, wallet.currency))


def activity(db: Session, wallet: Wallet, page: int = 1, page_size: int = 10) -> tuple[list[Activity], int]:
    account = _ledger(db, wallet)
    base = select(Posting, JournalEntry).join(JournalEntry, JournalEntry.id == Posting.entry_id).where(
        Posting.account_id == account.id)
    total = db.scalar(select(func.count()).select_from(Posting).where(Posting.account_id == account.id))
    rows = db.execute(base.order_by(JournalEntry.created_at.desc(), Posting.id)
                      .offset((page - 1) * page_size).limit(page_size)).all()
    return [Activity(entry.id, entry.type, Money(p.amount, p.currency), entry.description, entry.created_at)
            for p, entry in rows], total


def move_to_salary(db: Session, user: User, wallet: Wallet, amount: int, idempotency_key: str,
                   client: ClientInfo) -> JournalEntry:
    entry = ledger_service.wallet_to_salary(db, user.id, wallet.id, Money(amount, wallet.currency),
                                            reference=f"wallet-to-salary:{wallet.id}:{idempotency_key}")
    audit(db, "wallet.moved_to_salary", client, user.id, wallet_id=str(wallet.id), amount=amount)
    db.commit()
    return entry


def linked_rule_id(db: Session, destination_type: str, destination_id: uuid.UUID) -> uuid.UUID | None:
    from app.db.models import SplitRule
    return db.scalar(select(SplitRule.id).where(SplitRule.destination_type == destination_type,
                                                SplitRule.destination_id == destination_id,
                                                SplitRule.deleted_at.is_(None)))
