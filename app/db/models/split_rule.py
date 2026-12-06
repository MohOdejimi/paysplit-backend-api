import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, Integer, String, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UTCDateTime, utcnow
from app.domain.split_engine import Method as SplitMethod


class DestinationType(StrEnum):
    WALLET = "wallet"
    BENEFICIARY = "beneficiary"


class RuleStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    PAUSED = "paused"


class SplitRule(Base):
    __tablename__ = "split_rules"
    __table_args__ = (
        CheckConstraint(
            "(method = 'fixed' AND fixed_amount > 0 AND percentage_bps IS NULL) OR "
            "(method = 'percentage' AND percentage_bps > 0 AND percentage_bps <= 10000 AND fixed_amount IS NULL)",
            name="method_value"),
        CheckConstraint("priority BETWEEN 1 AND 10", name="priority_range"),
        Index("uq_split_rules_destination_active", "destination_type", "destination_id", unique=True,
              postgresql_where=text("deleted_at IS NULL"), sqlite_where=text("deleted_at IS NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    name: Mapped[str] = mapped_column(String(60))
    destination_type: Mapped[str] = mapped_column(String(20))
    destination_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    method: Mapped[str] = mapped_column(String(20))
    fixed_amount: Mapped[int | None] = mapped_column(BigInteger)
    percentage_bps: Mapped[int | None] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3))
    priority: Mapped[int] = mapped_column(Integer, default=5)
    status: Mapped[str] = mapped_column(String(20), default=RuleStatus.DRAFT)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    @property
    def value(self) -> int:
        return self.fixed_amount if self.method == SplitMethod.FIXED else self.percentage_bps
