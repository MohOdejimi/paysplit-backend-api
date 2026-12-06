"""Account statements over a date range: for salary and each wallet, opening + credits - debits = closing."""

import csv
import io
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import AccountType, JournalEntry, LedgerAccount, Posting, User, Wallet
from app.domain.money import Money, to_major
from app.services import transaction_service

MAX_DAYS = 366


@dataclass
class Line:
    entry_id: uuid.UUID
    at: datetime
    type: str
    description: str
    reference: str
    credit: int
    debit: int
    balance: int


@dataclass
class Section:
    account: str  # "salary" or "wallet"
    wallet_id: uuid.UUID | None
    name: str
    opening: int
    credits: int
    debits: int
    closing: int
    lines: list[Line] = field(default_factory=list)

    @property
    def reconciles(self) -> bool:
        return self.opening + self.credits - self.debits == self.closing


@dataclass
class Statement:
    user: User
    currency: str
    start: date
    end: date
    generated_at: datetime
    sections: list[Section]

    def money(self, amount: int) -> str:
        return Money(amount, self.currency).format()


def date_range(user: User, start: date | None, end: date | None) -> tuple[date, date]:
    today = datetime.now(ZoneInfo(user.timezone)).date()
    end = end or today
    start = start or end.replace(day=1)
    if start > end:
        raise AppError(422, "INVALID_DATE_RANGE", "`from` must be on or before `to`.")
    if (end - start).days >= MAX_DAYS:
        raise AppError(422, "INVALID_DATE_RANGE", f"A statement can cover at most {MAX_DAYS} days.")
    return start, end


def _sum(db: Session, account_id: uuid.UUID, *conditions) -> int:
    return int(db.scalar(select(func.coalesce(func.sum(Posting.amount), 0))
                         .join(JournalEntry, JournalEntry.id == Posting.entry_id)
                         .where(Posting.account_id == account_id, *conditions)) or 0)


def build(db: Session, user: User, start: date, end: date, currency: str = "NGN",
          now: datetime | None = None) -> Statement:
    lo, hi = transaction_service.local_bounds(user, start, end)
    accounts = list(db.scalars(select(LedgerAccount).where(
        LedgerAccount.owner_user_id == user.id, LedgerAccount.currency == currency,
        LedgerAccount.type.in_(transaction_service.VISIBLE_ACCOUNTS))
        .order_by(LedgerAccount.type.desc(), LedgerAccount.created_at)))  # salary first, then wallets
    wallets = {w.id: w for w in db.scalars(select(Wallet).where(Wallet.user_id == user.id))}
    sections = []
    for account in accounts:
        opening = _sum(db, account.id, JournalEntry.created_at < lo)
        rows = db.execute(select(Posting, JournalEntry).join(JournalEntry, JournalEntry.id == Posting.entry_id)
                          .where(Posting.account_id == account.id, JournalEntry.created_at >= lo,
                                 JournalEntry.created_at < hi)
                          .order_by(JournalEntry.created_at, JournalEntry.id)).all()
        txns = {t.id: t for t in transaction_service.describe(db, user, [e for _, e in rows])}
        if account.type == AccountType.SALARY:
            name, wallet_id = "Salary account", None
        else:
            wallet = wallets.get(account.ref_id)
            name, wallet_id = (wallet.name if wallet else "Wallet"), account.ref_id
        section = Section(account.type, wallet_id, name, opening, 0, 0, 0)
        running = opening
        for posting, entry in rows:
            running += posting.amount
            t = txns[entry.id]
            section.lines.append(Line(entry.id, entry.created_at, entry.type, t.description, t.reference,
                                      max(posting.amount, 0), max(-posting.amount, 0), running))
            section.credits += max(posting.amount, 0)
            section.debits += max(-posting.amount, 0)
        section.closing = _sum(db, account.id, JournalEntry.created_at < hi)
        sections.append(section)
    return Statement(user, currency, start, end, now or datetime.now(ZoneInfo(user.timezone)), sections)


def to_csv(statement: Statement) -> str:
    out = io.StringIO()
    w = csv.writer(out)
    tz = ZoneInfo(statement.user.timezone)
    w.writerow(["PaySplit statement", f"{statement.user.first_name} {statement.user.last_name}",
                f"{statement.start.isoformat()} to {statement.end.isoformat()}", statement.currency])
    w.writerow([])
    w.writerow(["account", "opening", "credits", "debits", "closing"])
    for s in statement.sections:
        w.writerow([s.name, *(str(to_major(Money(v, statement.currency)))
                              for v in (s.opening, s.credits, s.debits, s.closing))])
    w.writerow([])
    w.writerow(["date", "account", "type", "description", "reference", "credit", "debit", "balance", "entry_id"])
    for s in statement.sections:
        for line in s.lines:
            w.writerow([line.at.astimezone(tz).strftime("%Y-%m-%d %H:%M"), s.name, line.type, line.description,
                        line.reference, *(str(to_major(Money(v, statement.currency)))
                                          for v in (line.credit, line.debit, line.balance)), str(line.entry_id)])
    return out.getvalue()

