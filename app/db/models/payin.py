import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import BigInteger, ForeignKey, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UTCDateTime, utcnow


class PayinSource(StrEnum):
    WEBHOOK = "webhook"
    SIMULATED = "simulated"


class IncomingPayment(Base):
    """A confirmed credit to a salary account. One row (and one ledger entry) per provider transaction."""

    __tablename__ = "incoming_payments"
    __table_args__ = (UniqueConstraint("provider", "provider_transaction_id",
                                       name="uq_incoming_payments_provider_transaction"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    salary_account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("salary_accounts.id", ondelete="RESTRICT"))
    provider: Mapped[str] = mapped_column(String(20))
    provider_transaction_id: Mapped[str] = mapped_column(String(64))
    provider_reference: Mapped[str | None] = mapped_column(String(100))
    amount: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(20), default="confirmed")
    source: Mapped[str] = mapped_column(String(20), default=PayinSource.WEBHOOK)
    payer_name: Mapped[str | None] = mapped_column(String(200))
    narration: Mapped[str | None] = mapped_column(String(255))
    journal_entry_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("journal_entries.id", ondelete="RESTRICT"))
    raw_event_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("webhook_events.id", ondelete="SET NULL"))
    confirmed_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
