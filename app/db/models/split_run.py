import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import BigInteger, ForeignKey, Index, Integer, String, UniqueConstraint, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, UTCDateTime, utcnow


class SplitTrigger(StrEnum):
    AUTO = "auto"
    MANUAL = "manual"


class ExecutionStatus(StrEnum):
    PENDING = "pending"
    SUCCESSFUL = "successful"
    PARTIALLY_COMPLETED = "partially_completed"
    FAILED = "failed"


class ItemStatus(StrEnum):
    SUCCESS = "success"
    PENDING = "pending"
    FAILED = "failed"
    SKIPPED = "skipped"


class SplitExecution(Base):
    """One run of a user's active rules over a sum of salary money."""

    __tablename__ = "split_executions"
    __table_args__ = (
        UniqueConstraint("incoming_payment_id", name="uq_split_executions_incoming_payment_id"),
        UniqueConstraint("user_id", "idempotency_key", name="uq_split_executions_user_idempotency_key"),
        Index("uq_split_executions_auto_cycle", "user_id", "pay_cycle", unique=True,
              postgresql_where=text("trigger = 'auto'"), sqlite_where=text("trigger = 'auto'")),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    reference: Mapped[str] = mapped_column(String(60), unique=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    trigger: Mapped[str] = mapped_column(String(20))
    incoming_payment_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("incoming_payments.id", ondelete="RESTRICT"))
    idempotency_key: Mapped[str | None] = mapped_column(String(64))
    pay_cycle: Mapped[str] = mapped_column(String(7))
    currency: Mapped[str] = mapped_column(String(3))
    salary_amount: Mapped[int] = mapped_column(BigInteger)
    available_amount: Mapped[int] = mapped_column(BigInteger)
    total_allocated: Mapped[int] = mapped_column(BigInteger, default=0)
    remaining: Mapped[int] = mapped_column(BigInteger, default=0)
    status: Mapped[str] = mapped_column(String(30), default=ExecutionStatus.PENDING)
    failure_reason: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    items: Mapped[list["SplitExecutionItem"]] = relationship(
        back_populates="execution", order_by="SplitExecutionItem.position", cascade="all, delete-orphan")


class SplitExecutionItem(Base):
    """A rule's outcome in one run. The rule fields are copied so history survives rule edits and deletes."""

    __tablename__ = "split_execution_items"
    __table_args__ = (UniqueConstraint("execution_id", "position", name="uq_split_execution_items_position"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    execution_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("split_executions.id", ondelete="CASCADE"),
                                                    index=True)
    position: Mapped[int] = mapped_column(Integer)
    rule_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("split_rules.id", ondelete="SET NULL"), index=True)
    rule_name: Mapped[str] = mapped_column(String(60))
    destination_type: Mapped[str] = mapped_column(String(20))
    destination_id: Mapped[uuid.UUID] = mapped_column(Uuid, index=True)
    destination_name: Mapped[str | None] = mapped_column(String(200))
    method: Mapped[str] = mapped_column(String(20))
    value: Mapped[int] = mapped_column(BigInteger)
    priority: Mapped[int] = mapped_column(Integer)
    requested: Mapped[int] = mapped_column(BigInteger)
    allocated: Mapped[int] = mapped_column(BigInteger, default=0)
    status: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(String(40))
    journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("journal_entries.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)

    execution: Mapped[SplitExecution] = relationship(back_populates="items")
    transfer: Mapped["Transfer | None"] = relationship(back_populates="item", uselist=False)  # noqa: F821
