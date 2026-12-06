import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import BigInteger, Boolean, ForeignKey, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, UTCDateTime, utcnow


class TransferStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    RETRYING = "retrying"
    SUCCESS = "success"
    FAILED = "failed"
    REVERSED = "reversed"


IN_FLIGHT = frozenset({TransferStatus.PENDING, TransferStatus.PROCESSING, TransferStatus.RETRYING})
FINAL = frozenset({TransferStatus.SUCCESS, TransferStatus.FAILED, TransferStatus.REVERSED})


class Transfer(Base):
    """A payout to a beneficiary. Funds are already reserved (salary -> payable) when the row is created."""

    __tablename__ = "transfers"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # Sent to the provider unchanged on every retry, so a retry can never pay twice.
    reference: Mapped[str] = mapped_column(String(100), unique=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    split_execution_item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("split_execution_items.id", ondelete="RESTRICT"), unique=True)
    beneficiary_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("beneficiaries.id", ondelete="RESTRICT"),
                                                      index=True)
    amount: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    bank_code: Mapped[str] = mapped_column(String(20))
    account_number: Mapped[str] = mapped_column(String(20))
    account_name: Mapped[str] = mapped_column(String(200))
    narration: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20), default=TransferStatus.PENDING, index=True)
    provider: Mapped[str | None] = mapped_column(String(20))
    provider_transfer_id: Mapped[str | None] = mapped_column(String(64))
    provider_status: Mapped[str | None] = mapped_column(String(30))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    last_error: Mapped[str | None] = mapped_column(String(255))
    reserve_entry_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("journal_entries.id", ondelete="RESTRICT"))
    # payable -> external on success; the return entry is the release (failed) or refund (reversed after success).
    settle_entry_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("journal_entries.id", ondelete="RESTRICT"))
    return_entry_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("journal_entries.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    item = relationship("SplitExecutionItem", back_populates="transfer")
    attempt_log: Mapped[list["TransferAttempt"]] = relationship(
        back_populates="transfer", order_by="TransferAttempt.created_at", cascade="all, delete-orphan")


class TransferAttempt(Base):
    """Every provider interaction for a transfer: initiate, lookup, webhook, reconcile or simulate."""

    __tablename__ = "transfer_attempts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    transfer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("transfers.id", ondelete="CASCADE"), index=True)
    action: Mapped[str] = mapped_column(String(20))
    outcome: Mapped[str] = mapped_column(String(20))  # ok | error | not_found
    provider_status: Mapped[str | None] = mapped_column(String(30))
    error: Mapped[str | None] = mapped_column(String(255))
    retryable: Mapped[bool | None] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    transfer: Mapped[Transfer] = relationship(back_populates="attempt_log")
