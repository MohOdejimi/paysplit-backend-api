"""The user's money movements, read straight from the ledger: one transaction per journal entry that touches
their salary or a wallet. Settlement entries (holding account -> bank) only move money the user already sent, so
they show up as the status of the beneficiary transfer instead of as rows of their own."""

import base64
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select, union
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import (
    AccountType,
    EntryType,
    IncomingPayment,
    JournalEntry,
    LedgerAccount,
    Posting,
    SplitExecution,
    SplitExecutionItem,
    Transfer,
    TransferStatus,
    User,
    Wallet,
)
from app.domain.money import Money

VISIBLE_ACCOUNTS = (AccountType.SALARY, AccountType.WALLET)
TYPES = (EntryType.SALARY_RECEIVED, EntryType.WALLET_ALLOCATION, EntryType.WALLET_TO_SALARY,
         EntryType.BENEFICIARY_TRANSFER, EntryType.TRANSFER_REVERSAL, EntryType.REVERSAL)
DIRECTION = {EntryType.SALARY_RECEIVED: "in", EntryType.TRANSFER_REVERSAL: "in",
             EntryType.BENEFICIARY_TRANSFER: "out", EntryType.WALLET_ALLOCATION: "internal",
             EntryType.WALLET_TO_SALARY: "internal", EntryType.REVERSAL: "internal"}
NOT_FOUND = AppError(404, "TRANSACTION_NOT_FOUND", "Transaction not found.")


@dataclass(frozen=True)
class Party:
    kind: str  # salary | wallet | beneficiary | payer
    id: uuid.UUID | None
    name: str


@dataclass(frozen=True)
class Txn:
    id: uuid.UUID
    type: str
    direction: str
    status: str
    amount: Money
    fee: Money
    source: Party
    destination: Party
    description: str
    reference: str
    provider_reference: str | None
    failure_reason: str | None
    rule_id: uuid.UUID | None
    rule_name: str | None
    split_execution_id: uuid.UUID | None
    split_reference: str | None
    transfer_id: uuid.UUID | None
    incoming_payment_id: uuid.UUID | None
    created_at: datetime
    completed_at: datetime | None


@dataclass(frozen=True)
class Filters:
    type: str | None = None
    status: str | None = None
    wallet_id: uuid.UUID | None = None
    beneficiary_id: uuid.UUID | None = None
    start: datetime | None = None
    end: datetime | None = None
    q: str | None = None


def local_bounds(user: User, start: date | None, end: date | None) -> tuple[datetime | None, datetime | None]:
    """Inclusive local dates -> [start, end) in UTC for the user's timezone."""
    tz = ZoneInfo(user.timezone)
    lo = datetime.combine(start, time.min, tz) if start else None
    hi = datetime.combine(end + timedelta(days=1), time.min, tz) if end else None
    return lo, hi


def _visible(user_id: uuid.UUID, wallet_id: uuid.UUID | None = None):
    query = (select(Posting.entry_id).join(LedgerAccount, LedgerAccount.id == Posting.account_id)
             .where(LedgerAccount.owner_user_id == user_id))
    if wallet_id:
        return query.where(LedgerAccount.type == AccountType.WALLET, LedgerAccount.ref_id == wallet_id)
    return query.where(LedgerAccount.type.in_(VISIBLE_ACCOUNTS))


def _transfer_entries(*conditions):
    return union(select(Transfer.reserve_entry_id).where(*conditions),
                 select(Transfer.return_entry_id).where(Transfer.return_entry_id.is_not(None), *conditions))


def _search(user: User, q: str):
    like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    wallets = select(Wallet.id).where(Wallet.user_id == user.id, Wallet.name.ilike(like, escape="\\"))
    return or_(
        JournalEntry.description.ilike(like, escape="\\"),
        JournalEntry.id.in_(_transfer_entries(Transfer.user_id == user.id, or_(
            Transfer.account_name.ilike(like, escape="\\"), Transfer.reference.ilike(like, escape="\\")))),
        JournalEntry.id.in_(select(SplitExecutionItem.journal_entry_id)
                            .join(SplitExecution, SplitExecution.id == SplitExecutionItem.execution_id)
                            .where(SplitExecution.user_id == user.id, or_(
                                SplitExecutionItem.rule_name.ilike(like, escape="\\"),
                                SplitExecutionItem.destination_name.ilike(like, escape="\\")))),
        JournalEntry.id.in_(select(IncomingPayment.journal_entry_id).where(
            IncomingPayment.user_id == user.id, or_(IncomingPayment.payer_name.ilike(like, escape="\\"),
                                                    IncomingPayment.provider_transaction_id.ilike(like, escape="\\")))),
        JournalEntry.id.in_(select(Posting.entry_id).join(LedgerAccount, LedgerAccount.id == Posting.account_id)
                            .where(LedgerAccount.owner_user_id == user.id, LedgerAccount.ref_id.in_(wallets))),
    )


def _query(user: User, f: Filters):
    query = select(JournalEntry).where(JournalEntry.id.in_(_visible(user.id)))
    if f.type:
        query = query.where(JournalEntry.type == f.type)
    if f.status == TransferStatus.SUCCESS:
        query = query.where(or_(JournalEntry.type != EntryType.BENEFICIARY_TRANSFER, JournalEntry.id.in_(
            select(Transfer.reserve_entry_id).where(Transfer.user_id == user.id,
                                                    Transfer.status == TransferStatus.SUCCESS))))
    elif f.status:
        query = query.where(JournalEntry.id.in_(select(Transfer.reserve_entry_id).where(
            Transfer.user_id == user.id, Transfer.status == f.status)))
    if f.wallet_id:
        query = query.where(JournalEntry.id.in_(_visible(user.id, f.wallet_id)))
    if f.beneficiary_id:
        query = query.where(JournalEntry.id.in_(_transfer_entries(Transfer.user_id == user.id,
                                                                  Transfer.beneficiary_id == f.beneficiary_id)))
    if f.start:
        query = query.where(JournalEntry.created_at >= f.start)
    if f.end:
        query = query.where(JournalEntry.created_at < f.end)
    if f.q:
        query = query.where(_search(user, f.q))
    return query


def encode_cursor(t: Txn) -> str:
    return base64.urlsafe_b64encode(f"{t.created_at.isoformat()}|{t.id}".encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        at, entry_id = raw.split("|")
        return datetime.fromisoformat(at), uuid.UUID(entry_id)
    except ValueError as exc:
        raise AppError(422, "INVALID_CURSOR", "The cursor is not valid.") from exc


def list_transactions(db: Session, user: User, f: Filters, cursor: str | None, limit: int
                      ) -> tuple[list[Txn], str | None]:
    query = _query(user, f)
    if cursor:
        at, entry_id = _decode_cursor(cursor)
        query = query.where(or_(JournalEntry.created_at < at,
                                (JournalEntry.created_at == at) & (JournalEntry.id < entry_id)))
    entries = list(db.scalars(query.order_by(JournalEntry.created_at.desc(), JournalEntry.id.desc())
                              .limit(limit + 1)))
    txns = describe(db, user, entries[:limit])
    return txns, encode_cursor(txns[-1]) if len(entries) > limit else None


def get(db: Session, user: User, entry_id: uuid.UUID) -> Txn:
    entry = db.scalar(_query(user, Filters()).where(JournalEntry.id == entry_id))
    if entry is None:
        raise NOT_FOUND
    return describe(db, user, [entry])[0]


def describe(db: Session, user: User, entries: list[JournalEntry]) -> list[Txn]:
    """Turns ledger entries into user-facing transactions, loading everything they link to in a few queries."""
    if not entries:
        return []
    ids = [e.id for e in entries]
    accounts = {a.id: a for a in db.scalars(select(LedgerAccount).where(LedgerAccount.id.in_(
        {p.account_id for e in entries for p in e.postings})))}
    wallets = {w.id: w for w in db.scalars(select(Wallet).where(Wallet.id.in_(
        {a.ref_id for a in accounts.values() if a.type == AccountType.WALLET})))}
    transfers: dict[uuid.UUID, Transfer] = {}
    for t in db.scalars(select(Transfer).where(Transfer.user_id == user.id, or_(
            Transfer.reserve_entry_id.in_(ids), Transfer.return_entry_id.in_(ids)))):
        transfers[t.reserve_entry_id] = t
        if t.return_entry_id:
            transfers[t.return_entry_id] = t
    items = {i.journal_entry_id: i for i in db.scalars(
        select(SplitExecutionItem).where(SplitExecutionItem.journal_entry_id.in_(ids)))}
    transfer_items = {t.split_execution_item_id for t in transfers.values() if t.split_execution_item_id}
    for i in db.scalars(select(SplitExecutionItem).where(SplitExecutionItem.id.in_(transfer_items))):
        items.setdefault(i.journal_entry_id, i)
    by_item = {i.id: i for i in items.values()}
    executions = {e.id: e for e in db.scalars(select(SplitExecution).where(SplitExecution.id.in_(
        {i.execution_id for i in items.values()} | {e.split_execution_id for e in entries if e.split_execution_id})))}
    payments = {p.journal_entry_id: p for p in db.scalars(
        select(IncomingPayment).where(IncomingPayment.user_id == user.id, IncomingPayment.journal_entry_id.in_(ids)))}

    def party(account: LedgerAccount, entry: JournalEntry) -> Party:
        if account.type == AccountType.SALARY:
            return Party("salary", None, "Salary account")
        if account.type == AccountType.WALLET:
            wallet = wallets.get(account.ref_id)
            return Party("wallet", account.ref_id, wallet.name if wallet else "Wallet")
        transfer = transfers.get(entry.id)
        if transfer is not None:
            return Party("beneficiary", transfer.beneficiary_id, transfer.account_name)
        payment = payments.get(entry.id)
        return Party("payer", None, (payment.payer_name if payment else None) or "External")

    out = []
    for entry in entries:
        postings = entry.postings
        currency = postings[0].currency
        amount = sum(p.amount for p in postings if p.amount > 0)
        source = party(accounts[next(p.account_id for p in postings if p.amount < 0)], entry)
        destination = party(accounts[next(p.account_id for p in postings if p.amount > 0)], entry)
        transfer, payment = transfers.get(entry.id), payments.get(entry.id)
        item = items.get(entry.id) or (by_item.get(transfer.split_execution_item_id) if transfer else None)
        execution = executions.get(item.execution_id if item else entry.split_execution_id)
        is_send = entry.type == EntryType.BENEFICIARY_TRANSFER
        status = transfer.status if (transfer and is_send) else TransferStatus.SUCCESS
        if is_send:
            description = f"Transfer to {destination.name}"
        elif entry.type == EntryType.TRANSFER_REVERSAL:
            description = f"Returned from {source.name}" + (
                f" ({transfer.status} transfer)" if transfer else "")
        elif entry.type == EntryType.SALARY_RECEIVED:
            description = f"Salary received from {source.name}" if payment and payment.payer_name else "Salary received"
        elif entry.type == EntryType.WALLET_ALLOCATION:
            description = f"Split to {destination.name}"
        elif entry.type == EntryType.WALLET_TO_SALARY:
            description = f"Moved from {source.name} to salary"
        else:
            description = entry.description or entry.type.replace("_", " ").capitalize()
        if payment:
            reference, provider_ref = payment.provider_transaction_id, payment.provider_reference
        elif transfer:
            reference, provider_ref = transfer.reference, transfer.provider_transfer_id
        else:
            reference, provider_ref = (execution.reference if execution else f"txn_{entry.id.hex[:16]}"), None
        failure = None
        if transfer and transfer.status in (TransferStatus.FAILED, TransferStatus.REVERSED, TransferStatus.RETRYING):
            failure = transfer.last_error or (item.reason if item else None) or f"transfer_{transfer.status}"
        out.append(Txn(
            id=entry.id, type=entry.type, direction=DIRECTION.get(entry.type, "internal"), status=status,
            amount=Money(amount, currency), fee=Money(0, currency), source=source, destination=destination,
            description=description, reference=reference, provider_reference=provider_ref, failure_reason=failure,
            rule_id=item.rule_id if item else None, rule_name=item.rule_name if item else None,
            split_execution_id=execution.id if execution else None,
            split_reference=execution.reference if execution else None,
            transfer_id=transfer.id if transfer else None,
            incoming_payment_id=payment.id if payment else None, created_at=entry.created_at,
            completed_at=(transfer.completed_at if (transfer and is_send) else entry.created_at)))
    return out
