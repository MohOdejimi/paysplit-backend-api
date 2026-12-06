import logging
import time

import httpx
import sentry_sdk
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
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
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.core.openapi import install as install_openapi
from app.db.session import engine

configure_logging(settings.log_level, settings.json_logs)


def init_sentry(dsn: str) -> None:
    # sentry-sdk 3 replaced send_default_pii with data_collection: no user identity, no request bodies (NIN, selfies).
    sentry_sdk.init(
        dsn=dsn,
        environment=settings.environment,
        traces_sample_rate=0.1,
        data_collection={"user_info": False, "http_bodies": []},
    )


if settings.sentry_dsn:
    init_sentry(settings.sentry_dsn)

logger = logging.getLogger("paysplit")

app = FastAPI(title=settings.app_name, version="1.0.0")
register_error_handlers(app)
if settings.cors_origin_list:
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origin_list, allow_credentials=False,
                       allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                       allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"],
                       expose_headers=["X-Request-ID", "Content-Disposition"], max_age=600)
app.add_middleware(RequestContextMiddleware)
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

install_openapi(app)

@app.get("/health", tags=["health"])
def health() -> dict:
    return {"status": "ok"}


_provider_cache: dict[str, tuple[float, str]] = {}
PROVIDERS = {"flutterwave": lambda: settings.flw_base_url, "smile_id": lambda: (
    "https://testapi.smileidentity.com" if settings.smile_id_environment == "sandbox" else "https://api.smileidentity.com")}


def _provider_status(name: str, configured: bool) -> str:
    """Can we reach the provider at all (any HTTP answer counts)? Cached for a minute so probes stay cheap."""
    if not configured:
        return "not_configured"
    cached = _provider_cache.get(name)
    if cached and time.monotonic() - cached[0] < 60:
        return cached[1]
    try:
        httpx.head(PROVIDERS[name](), timeout=3)
        status = "up"
    except httpx.HTTPError:
        status = "down"
    _provider_cache[name] = (time.monotonic(), status)
    return status


@app.get("/ready", tags=["health"])
@app.get("/health/ready", tags=["health"], include_in_schema=False)
def readiness(providers: bool = True) -> JSONResponse:
    """503 when the database is down. Provider reachability is reported but doesn't fail readiness."""
    body: dict = {"status": "ok", "database": "up"}
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        logger.warning("Readiness check failed: %s", type(exc).__name__)
        body.update(status="unavailable", database="down")
    if providers:
        body["providers"] = {"flutterwave": _provider_status("flutterwave", bool(settings.flw_secret_key)),
                             "smile_id": _provider_status("smile_id", bool(settings.smile_id_api_key))}
        if body["status"] == "ok" and "down" in body["providers"].values():
            body["status"] = "degraded"
    return JSONResponse(status_code=503 if body["database"] == "down" else 200, content=body)
