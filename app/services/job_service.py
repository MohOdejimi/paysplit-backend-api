"""Claims on (job, period, subject) so a scheduled job, or a per-user step inside one, runs once per period."""

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.db.models import JobRun, JobStatus

# A run still marked running after this long is assumed to have crashed and can be taken over.
STALE_RUNNING = timedelta(minutes=10)


def period_for(now: datetime, interval: timedelta) -> str:
    """The UTC bucket a run belongs to, e.g. 2026-12-06T14:05Z for a 5-minute job."""
    minutes = max(int(interval.total_seconds() // 60), 1)
    since_midnight = now.hour * 60 + now.minute
    start = since_midnight - since_midnight % minutes if minutes < 1440 else 0
    return f"{now:%Y-%m-%d}T{start // 60:02d}:{start % 60:02d}Z"


def claim(db: Session, job: str, period: str, subject: str = "", trigger: str = "cron",
          now: datetime | None = None) -> tuple[JobRun | None, str]:
    """Returns (run, "claimed") or (None, "already_ran" | "running")."""
    now = now or utcnow()
    query = (select(JobRun).where(JobRun.job == job, JobRun.period == period, JobRun.subject == subject)
             .with_for_update().execution_options(populate_existing=True))
    run = db.scalar(query)
    if run is None:
        run = JobRun(job=job, period=period, subject=subject, trigger=trigger, status=JobStatus.RUNNING,
                     attempts=1, started_at=now)
        try:
            with db.begin_nested():
                db.add(run)
                db.flush()
        except IntegrityError:
            db.rollback()
            return None, "running"
        db.commit()
        return run, "claimed"
    if run.status == JobStatus.SUCCEEDED:
        db.rollback()
        return None, "already_ran"
    if run.status == JobStatus.RUNNING and run.started_at > now - STALE_RUNNING:
        db.rollback()
        return None, "running"
    run.status, run.started_at, run.finished_at, run.error = JobStatus.RUNNING, now, None, None
    run.attempts += 1
    run.trigger = trigger
    db.commit()
    return run, "claimed"


def finish(db: Session, run: JobRun, counts: dict[str, int] | None = None) -> None:
    run = db.merge(run)
    run.status, run.counts, run.finished_at = JobStatus.SUCCEEDED, counts or {}, utcnow()
    db.commit()


def fail(db: Session, run: JobRun, error: str) -> None:
    run = db.merge(run)
    run.status, run.error, run.finished_at = JobStatus.FAILED, error[:255], utcnow()
    db.commit()


def list_runs(db: Session, job: str | None, page: int, page_size: int) -> tuple[list[JobRun], int]:
    query = select(JobRun).where(JobRun.subject == "")
    if job:
        query = query.where(JobRun.job == job)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(query.order_by(JobRun.started_at.desc(), JobRun.id)
                      .offset((page - 1) * page_size).limit(page_size))
    return list(rows), total
