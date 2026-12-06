import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import JSON, Integer, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UTCDateTime, utcnow


class JobStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class JobRun(Base):
    """One run of a scheduled job for a period. A per-user subject marks work done once per user (e.g. an email)."""

    __tablename__ = "job_runs"
    __table_args__ = (UniqueConstraint("job", "period", "subject", name="uq_job_runs_job_period_subject"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    job: Mapped[str] = mapped_column(String(40), index=True)
    period: Mapped[str] = mapped_column(String(40))
    subject: Mapped[str] = mapped_column(String(40), default="")
    trigger: Mapped[str] = mapped_column(String(10), default="cron")  # cron | admin
    status: Mapped[str] = mapped_column(String(20), default=JobStatus.RUNNING)
    attempts: Mapped[int] = mapped_column(Integer, default=1)
    counts: Mapped[dict | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(String(255))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
