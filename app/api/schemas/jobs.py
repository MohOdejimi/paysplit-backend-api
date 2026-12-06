import uuid
from datetime import datetime

from pydantic import BaseModel

from app.db.models import JobRun
from app.jobs.tasks import JobOutcome


class JobResult(BaseModel):
    job: str
    period: str
    status: str
    counts: dict[str, int]
    error: str | None

    @classmethod
    def of(cls, o: JobOutcome) -> "JobResult":
        return cls(job=o.job, period=o.period, status=o.status, counts=o.counts, error=o.error)


class JobRunResponse(BaseModel):
    id: uuid.UUID
    job: str
    period: str
    trigger: str
    status: str
    attempts: int
    counts: dict[str, int] | None
    error: str | None
    started_at: datetime
    finished_at: datetime | None

    @classmethod
    def of(cls, r: JobRun) -> "JobRunResponse":
        return cls(id=r.id, job=r.job, period=r.period, trigger=r.trigger, status=r.status, attempts=r.attempts,
                   counts=r.counts, error=r.error, started_at=r.started_at, finished_at=r.finished_at)
