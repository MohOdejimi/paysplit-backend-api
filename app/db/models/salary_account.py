import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import ForeignKey, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UTCDateTime, utcnow


class SalaryAccountStatus(StrEnum):
    PENDING = "pending"
    ACTIVE = "active"
    FAILED = "failed"


class SalaryAccount(Base):
    """The user's provider-issued virtual account that their employer pays salary into."""

    __tablename__ = "salary_accounts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), unique=True)
    provider: Mapped[str] = mapped_column(String(20))
    currency: Mapped[str] = mapped_column(String(3))
    # Our tx_ref for the account; Flutterwave's order_ref is kept too since pay-ins may quote either.
    provider_account_ref: Mapped[str] = mapped_column(String(64), unique=True)
    provider_order_ref: Mapped[str | None] = mapped_column(String(64), index=True)
    # Not unique: the Flutterwave sandbox hands every customer the same mock number.
    account_number: Mapped[str | None] = mapped_column(String(20), index=True)
    account_name: Mapped[str | None] = mapped_column(String(200))
    bank_name: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20), default=SalaryAccountStatus.PENDING)
    failure_reason: Mapped[str | None] = mapped_column(String(255))
    activated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
