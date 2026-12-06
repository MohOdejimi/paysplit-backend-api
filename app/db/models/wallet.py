import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import BigInteger, ForeignKey, Index, String, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UTCDateTime, utcnow


class WalletCategory(StrEnum):
    SAVINGS = "savings"
    EMERGENCY = "emergency"
    RENT = "rent"
    BILLS = "bills"
    EDUCATION = "education"
    TRAVEL = "travel"
    INVESTMENT = "investment"
    OTHER = "other"


class Wallet(Base):
    """A named pot inside the user's salary money. Its balance lives on the ledger, not here."""

    __tablename__ = "wallets"
    __table_args__ = (
        Index("uq_wallets_user_name_active", "user_id", text("lower(name)"), unique=True,
              postgresql_where=text("deleted_at IS NULL"), sqlite_where=text("deleted_at IS NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    name: Mapped[str] = mapped_column(String(60))
    category: Mapped[str] = mapped_column(String(20))
    currency: Mapped[str] = mapped_column(String(3))
    # Informational goal in minor units; never blocks allocations.
    target_amount: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
