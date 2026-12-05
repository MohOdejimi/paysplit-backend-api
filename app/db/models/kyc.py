import uuid
from datetime import date, datetime

from sqlalchemy import Date, ForeignKey, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UTCDateTime, utcnow
from app.domain.kyc import KycIdType, KycStatus

__all__ = ["KycIdType", "KycStatus", "KycVerification"]


class KycVerification(Base):
    """One verification attempt. The user's current KYC state is their latest row."""

    __tablename__ = "kyc_verifications"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(20))
    country: Mapped[str] = mapped_column(String(2))
    id_type: Mapped[str] = mapped_column(String(10))
    id_last4: Mapped[str] = mapped_column(String(4))
    id_number_hash: Mapped[str] = mapped_column(String(64), index=True)
    # Encrypted only until the job is submitted, then wiped.
    id_number_encrypted: Mapped[str | None] = mapped_column(Text)
    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))
    date_of_birth: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(30), default=KycStatus.IN_PROGRESS, index=True)
    provider_job_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    provider_user_id: Mapped[str | None] = mapped_column(String(64))
    provider_result: Mapped[str | None] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    consent_at: Mapped[datetime] = mapped_column(UTCDateTime)
    submitted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_polled_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
