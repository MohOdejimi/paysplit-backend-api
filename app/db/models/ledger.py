import uuid
from datetime import datetime

from sqlalchemy import (
    DDL,
    BigInteger,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    String,
    UniqueConstraint,
    Uuid,
    event,
)
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from app.db.base import Base, UTCDateTime, utcnow
from app.db.ledger_ddl import POSTGRES_CREATE, SQLITE_CREATE
from app.domain.ledger import NON_NEGATIVE_TYPES, AccountType, EntryType

__all__ = ["AccountType", "EntryType", "JournalEntry", "LedgerAccount", "LedgerImmutableError", "Posting"]

_NON_NEGATIVE_SQL = ", ".join(f"'{t.value}'" for t in sorted(NON_NEGATIVE_TYPES))


class LedgerAccount(Base):
    """A balance holder. `balance` caches SUM(postings.amount) and is updated in the posting transaction."""

    __tablename__ = "ledger_accounts"
    __table_args__ = (
        UniqueConstraint("id", "currency", name="uq_ledger_accounts_id_currency"),
        CheckConstraint(f"balance >= 0 OR type NOT IN ({_NON_NEGATIVE_SQL})", name="balance_non_negative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # Deterministic key, e.g. "salary:NGN:<user_id>", so get-or-create is race-safe.
    code: Mapped[str] = mapped_column(String(160), unique=True)
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    type: Mapped[str] = mapped_column(String(30))
    currency: Mapped[str] = mapped_column(String(3))
    # Wallet or beneficiary this account belongs to (tables arrive in Phase 5).
    ref_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True)
    balance: Mapped[int] = mapped_column(BigInteger, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class JournalEntry(Base):
    """Immutable. Corrections are new entries (see reverses_entry_id), never updates."""

    __tablename__ = "journal_entries"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    reference: Mapped[str] = mapped_column(String(160), unique=True)
    type: Mapped[str] = mapped_column(String(30), index=True)
    description: Mapped[str | None] = mapped_column(String(255))
    split_execution_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True)
    reverses_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("journal_entries.id", ondelete="RESTRICT"), unique=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)

    postings: Mapped[list["Posting"]] = relationship(
        back_populates="entry", order_by="Posting.amount", lazy="selectin", passive_deletes="all"
    )


class Posting(Base):
    __tablename__ = "postings"
    __table_args__ = (
        CheckConstraint("amount <> 0", name="amount_non_zero"),
        ForeignKeyConstraint(
            ["account_id", "currency"],
            ["ledger_accounts.id", "ledger_accounts.currency"],
            name="fk_postings_account_currency_ledger_accounts",
            ondelete="RESTRICT",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    entry_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("journal_entries.id", ondelete="RESTRICT"), index=True)
    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, index=True)
    # Signed minor units: positive adds to the account balance, negative removes from it.
    amount: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    entry: Mapped[JournalEntry] = relationship(back_populates="postings")


class LedgerImmutableError(RuntimeError):
    pass


@event.listens_for(Session, "before_flush")
def _reject_ledger_mutation(session: Session, _flush_context, _instances) -> None:
    for obj in (*session.dirty, *session.deleted):
        if isinstance(obj, JournalEntry | Posting) and (obj in session.deleted or session.is_modified(obj)):
            raise LedgerImmutableError(f"{type(obj).__name__} rows are append-only")


def _attach(table, statements: list[str], dialect: str) -> None:
    for statement in statements:
        # DDL() applies %-formatting, so escape the literal % in RAISE messages.
        event.listen(table, "after_create", DDL(statement.replace("%", "%%")).execute_if(dialect=dialect))


# Triggers reference both tables, so they are created after the last one (postings).
_attach(Posting.__table__, POSTGRES_CREATE, "postgresql")
_attach(Posting.__table__, SQLITE_CREATE, "sqlite")
