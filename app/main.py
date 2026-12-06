import logging

import sentry_sdk
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.routers import (
    admin,
    auth,
    beneficiaries,
    dashboard,
    notifications,
    jobs,
    kyc,
    me,
    rules,
    salary_account,
    splits,
    statements,
    transactions,
    transfers,
    wallets,
    webhooks,
)
from app.core.config import settings
from app.core.errors import register_error_handlers
from app.db.session import engine

if settings.sentry_dsn:
    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        environment=settings.environment,
        traces_sample_rate=0.1,
    )

logger = logging.getLogger("paysplit")

app = FastAPI(title=settings.app_name, version="0.1.0")
register_error_handlers(app)
app.include_router(auth.router)
app.include_router(me.router)
app.include_router(kyc.router)
app.include_router(salary_account.router)
app.include_router(wallets.router)
app.include_router(beneficiaries.router)
app.include_router(rules.router)
app.include_router(splits.router)
app.include_router(transfers.router)
app.include_router(dashboard.router)
app.include_router(transactions.router)
app.include_router(statements.router)
app.include_router(notifications.router)
app.include_router(admin.router)
app.include_router(webhooks.router)
app.include_router(jobs.router)


@app.get("/health", tags=["health"])
def health() -> dict:
    return {"status": "ok"}


@app.get("/health/ready", tags=["health"])
def readiness() -> JSONResponse:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        logger.warning("Readiness check failed: %s", type(exc).__name__)
        return JSONResponse(status_code=503, content={"status": "unavailable", "database": "down"})
    return JSONResponse(content={"status": "ok", "database": "up"})
