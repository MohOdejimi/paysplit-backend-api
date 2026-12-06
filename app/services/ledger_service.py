import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import AccountType, EntryType, JournalEntry, LedgerAccount, Posting
from app.domain.ledger import (
    NON_NEGATIVE_TYPES,
    SYSTEM_ACCOUNT_TYPES,
    LedgerError,
    Line,
    reversal_of,
    transfer,
    validate_lines,
)
from app.domain.money import Money, normalize_currency


def account_code(type: AccountType, currency: str, owner_user_id: uuid.UUID | None = None,
                 ref_id: uuid.UUID | None = None) -> str:
    return ":".join(str(part) for part in (type.value, currency, owner_user_id, ref_id) if part is not None)


def get_or_create_account(db: Session, type: AccountType, currency: str,
                          owner_user_id: uuid.UUID | None = None, ref_id: uuid.UUID | None = None) -> LedgerAccount:
    currency = normalize_currency(currency)
    if (type in SYSTEM_ACCOUNT_TYPES) != (owner_user_id is None):
        raise LedgerError(f"{type} accounts {'must not' if type in SYSTEM_ACCOUNT_TYPES else 'must'} have an owner")
    if (type == AccountType.WALLET) != (ref_id is not None):
        raise LedgerError("Wallet accounts, and only wallet accounts, take a ref_id")
    code = account_code(type, currency, owner_user_id, ref_id)
    if account := db.scalar(select(LedgerAccount).where(LedgerAccount.code == code)):
        return account
    account = LedgerAccount(code=code, type=type, currency=currency, owner_user_id=owner_user_id, ref_id=ref_id,
                            balance=0)
    try:
        with db.begin_nested():
            db.add(account)
    except IntegrityError:
        return db.scalars(select(LedgerAccount).where(LedgerAccount.code == code)).one()
    return account


def salary_account(db: Session, user_id: uuid.UUID, currency: str) -> LedgerAccount:
    return get_or_create_account(db, AccountType.SALARY, currency, user_id)


def payable_account(db: Session, user_id: uuid.UUID, currency: str) -> LedgerAccount:
    return get_or_create_account(db, AccountType.BENEFICIARY_PAYABLE, currency, user_id)


def wallet_account(db: Session, user_id: uuid.UUID, wallet_id: uuid.UUID, currency: str) -> LedgerAccount:
    return get_or_create_account(db, AccountType.WALLET, currency, user_id, wallet_id)


def system_account(db: Session, type: AccountType, currency: str) -> LedgerAccount:
    return get_or_create_account(db, type, currency)


def _signature(type: str, lines: Iterable[tuple[uuid.UUID, int, str]]) -> tuple:
    return type, sorted((str(a), amount, currency) for a, amount, currency in lines)


def _existing(db: Session, reference: str, type: str, lines: list[Line]) -> JournalEntry | None:
    entry = db.scalar(select(JournalEntry).where(JournalEntry.reference == reference))
    if entry is None:
        return None
    stored = _signature(entry.type, ((p.account_id, p.amount, p.currency) for p in entry.postings))
    wanted = _signature(type, ((ln.account_id, ln.money.amount, ln.money.currency) for ln in lines))
    if stored != wanted:
        raise AppError(409, "LEDGER_REFERENCE_CONFLICT", "This reference was already used for a different entry.",
                       {"reference": reference})
    return entry


def _apply_balances(db: Session, lines: list[Line]) -> None:
    deltas: dict[uuid.UUID, int] = defaultdict(int)
    currencies: dict[uuid.UUID, str] = {}
    for line in lines:
        deltas[line.account_id] += line.money.amount
        currencies[line.account_id] = line.money.currency
    accounts = {a.id: a for a in db.scalars(select(LedgerAccount).where(LedgerAccount.id.in_(deltas)))}
    for account_id, currency in currencies.items():
        account = accounts.get(account_id)
        if account is None:
            raise LedgerError(f"Unknown ledger account {account_id}")
        if account.currency != currency:
            raise LedgerError(f"Account {account.code} holds {account.currency}, not {currency}")
    # Fixed lock order (by id) so concurrent entries touching the same accounts cannot deadlock.
    for account_id in sorted(deltas, key=str):
        delta, account = deltas[account_id], accounts[account_id]
        if delta == 0:
            continue
        stmt = update(LedgerAccount).where(LedgerAccount.id == account_id)
        if account.type in NON_NEGATIVE_TYPES and delta < 0:
            stmt = stmt.where(LedgerAccount.balance + delta >= 0)
        result = db.execute(stmt.values(balance=LedgerAccount.balance + delta).execution_options(
            synchronize_session=False))
        if result.rowcount != 1:
            raise AppError(422, "INSUFFICIENT_FUNDS", "Not enough funds in the source account.",
                           {"account_type": account.type, "currency": account.currency})
    for account in accounts.values():
        db.expire(account, ["balance"])


def post_entry(db: Session, *, reference: str, type: EntryType, lines: Iterable[Line],
               description: str | None = None, split_execution_id: uuid.UUID | None = None,
               reverses_entry_id: uuid.UUID | None = None) -> JournalEntry:
    """Record a balanced entry. Replaying the same reference with the same lines returns the original entry."""
    lines = validate_lines(lines)
    if existing := _existing(db, reference, type, lines):
        return existing
    entry = JournalEntry(reference=reference, type=type, description=description,
                         split_execution_id=split_execution_id, reverses_entry_id=reverses_entry_id)
    try:
        with db.begin_nested():
            db.add(entry)
            db.flush()
            db.add_all(Posting(entry_id=entry.id, account_id=ln.account_id, amount=ln.money.amount,
                               currency=ln.money.currency) for ln in lines)
            db.flush()
            _apply_balances(db, lines)
    except IntegrityError:
        # Lost a race on the unique reference (or reversal) with a concurrent request.
        if existing := _existing(db, reference, type, lines):
            return existing
        raise
    db.refresh(entry, ["postings"])
    return entry


def reverse_entry(db: Session, entry: JournalEntry, reference: str, description: str | None = None) -> JournalEntry:
    """Compensating entry with every posting negated. An entry can be reversed once."""
    if entry.reverses_entry_id is not None:
        raise LedgerError("A reversal cannot itself be reversed; post a new entry instead")
    if prior := db.scalar(select(JournalEntry).where(JournalEntry.reverses_entry_id == entry.id)):
        if prior.reference != reference:
            raise AppError(409, "LEDGER_ALREADY_REVERSED", "This entry has already been reversed.",
                           {"reversal_reference": prior.reference})
        return prior
    lines = reversal_of(Line(p.account_id, Money(p.amount, p.currency)) for p in entry.postings)
    type = EntryType.TRANSFER_REVERSAL if entry.type == EntryType.BENEFICIARY_TRANSFER else EntryType.REVERSAL
    return post_entry(db, reference=reference, type=type, lines=lines,
                      description=description or f"Reversal of {entry.reference}",
                      split_execution_id=entry.split_execution_id, reverses_entry_id=entry.id)


# ---- money flows ------------------------------------------------------------------------------

def record_salary_received(db: Session, user_id: uuid.UUID, money: Money, reference: str) -> JournalEntry:
    source = system_account(db, AccountType.EXTERNAL_WORLD, money.currency)
    target = salary_account(db, user_id, money.currency)
    return post_entry(db, reference=reference, type=EntryType.SALARY_RECEIVED,
                      lines=transfer(source.id, target.id, money), description="Salary received")


def allocate_to_wallet(db: Session, user_id: uuid.UUID, wallet_id: uuid.UUID, money: Money, reference: str,
                       split_execution_id: uuid.UUID | None = None) -> JournalEntry:
    source = salary_account(db, user_id, money.currency)
    target = wallet_account(db, user_id, wallet_id, money.currency)
    return post_entry(db, reference=reference, type=EntryType.WALLET_ALLOCATION,
                      lines=transfer(source.id, target.id, money), split_execution_id=split_execution_id)


def wallet_to_salary(db: Session, user_id: uuid.UUID, wallet_id: uuid.UUID, money: Money,
                     reference: str) -> JournalEntry:
    source = wallet_account(db, user_id, wallet_id, money.currency)
    target = salary_account(db, user_id, money.currency)
    return post_entry(db, reference=reference, type=EntryType.WALLET_TO_SALARY,
                      lines=transfer(source.id, target.id, money))


def reserve_transfer(db: Session, user_id: uuid.UUID, money: Money, reference: str,
                     split_execution_id: uuid.UUID | None = None) -> JournalEntry:
    """Hold funds for a pending payout: salary -> payable, so they can't be allocated twice."""
    source = salary_account(db, user_id, money.currency)
    target = payable_account(db, user_id, money.currency)
    return post_entry(db, reference=reference, type=EntryType.BENEFICIARY_TRANSFER,
                      lines=transfer(source.id, target.id, money), split_execution_id=split_execution_id)


def settle_transfer(db: Session, user_id: uuid.UUID, money: Money, reference: str) -> JournalEntry:
    """Provider confirmed the payout: payable -> external world."""
    source = payable_account(db, user_id, money.currency)
    target = system_account(db, AccountType.EXTERNAL_WORLD, money.currency)
    return post_entry(db, reference=reference, type=EntryType.TRANSFER_SETTLEMENT,
                      lines=transfer(source.id, target.id, money))


def release_transfer(db: Session, user_id: uuid.UUID, money: Money, reference: str) -> JournalEntry:
    """Payout failed or was reversed: payable -> back to salary."""
    source = payable_account(db, user_id, money.currency)
    target = salary_account(db, user_id, money.currency)
    return post_entry(db, reference=reference, type=EntryType.TRANSFER_REVERSAL,
                      lines=transfer(source.id, target.id, money))


def refund_transfer(db: Session, user_id: uuid.UUID, money: Money, reference: str) -> JournalEntry:
    """A settled payout came back (provider reversal): external world -> salary."""
    source = system_account(db, AccountType.EXTERNAL_WORLD, money.currency)
    target = salary_account(db, user_id, money.currency)
    return post_entry(db, reference=reference, type=EntryType.TRANSFER_REVERSAL,
                      lines=transfer(source.id, target.id, money), description="Transfer reversed by provider")


# ---- balances & integrity ---------------------------------------------------------------------

def balance(db: Session, account: LedgerAccount) -> Money:
    db.refresh(account, ["balance"])
    return Money(account.balance, account.currency)


def derived_balance(db: Session, account: LedgerAccount) -> Money:
    total = db.scalar(select(func.coalesce(func.sum(Posting.amount), 0)).where(Posting.account_id == account.id))
    return Money(int(total), account.currency)


def user_accounts(db: Session, user_id: uuid.UUID) -> list[LedgerAccount]:
    return list(db.scalars(select(LedgerAccount).where(LedgerAccount.owner_user_id == user_id)
                           .order_by(LedgerAccount.type, LedgerAccount.currency, LedgerAccount.created_at)))


@dataclass(frozen=True)
class IntegrityReport:
    accounts_checked: int
    entries_checked: int
    balance_mismatches: list[dict]
    unbalanced_entries: list[str]
    totals_by_currency: dict[str, int]

    @property
    def ok(self) -> bool:
        return not self.balance_mismatches and not self.unbalanced_entries and not any(self.totals_by_currency.values())


def verify(db: Session) -> IntegrityReport:
    """Cached balances must equal SUM(postings), every entry must balance, and each currency must sum to zero."""
    sums = (select(Posting.account_id, func.sum(Posting.amount).label("total"))
            .group_by(Posting.account_id).subquery())
    rows = db.execute(select(LedgerAccount.code, LedgerAccount.currency, LedgerAccount.balance,
                             func.coalesce(sums.c.total, 0))
                      .outerjoin(sums, sums.c.account_id == LedgerAccount.id)).all()
    mismatches = [{"account": code, "currency": currency, "cached": cached, "derived": int(derived)}
                  for code, currency, cached, derived in rows if cached != int(derived)]
    totals: dict[str, int] = defaultdict(int)
    for _, currency, _, derived in rows:
        totals[currency] += int(derived)
    per_entry = (select(JournalEntry.reference, Posting.currency, func.sum(Posting.amount), func.count(Posting.id))
                 .outerjoin(Posting, Posting.entry_id == JournalEntry.id)
                 .group_by(JournalEntry.reference, Posting.currency))
    entry_rows = db.execute(per_entry).all()
    count_by_entry: dict[str, int] = defaultdict(int)
    bad = set()
    for reference, _, total, count in entry_rows:
        count_by_entry[reference] += count
        if total:
            bad.add(reference)
    bad |= {reference for reference, count in count_by_entry.items() if count < 2}
    return IntegrityReport(accounts_checked=len(rows), entries_checked=len(count_by_entry),
                           balance_mismatches=mismatches, unbalanced_entries=sorted(bad),
                           totals_by_currency=dict(totals))
