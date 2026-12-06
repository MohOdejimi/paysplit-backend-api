import hmac
from typing import Annotated

from fastapi import APIRouter, Header
from fastapi.responses import JSONResponse

from app.api.schemas.jobs import JobResult
from app.core.config import settings
from app.core.deps import DbSession, Email, Payments
from app.core.errors import AppError
from app.jobs import tasks

router = APIRouter(prefix="/internal/jobs", tags=["internal"])


@router.post("/{name}", response_model=JobResult, responses={500: {"model": JobResult}})
def run_job(name: str, db: DbSession, payments: Payments, email: Email,
            x_job_secret: Annotated[str | None, Header()] = None):
    """Called by the external cron. Safe to repeat: a second call in the same period returns `already_ran`."""
    if not settings.job_secret:
        raise AppError(503, "JOBS_DISABLED", "JOB_SECRET is not configured.")
    if not x_job_secret or not hmac.compare_digest(x_job_secret.encode(), settings.job_secret.encode()):
        raise AppError(401, "INVALID_JOB_SECRET", "Missing or wrong X-Job-Secret header.")
    result = JobResult.of(tasks.run(db, name, payments, email))
    if result.status == "failed":
        return JSONResponse(status_code=500, content=result.model_dump())
    return result
