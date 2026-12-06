import json
import logging

from fastapi import APIRouter, BackgroundTasks, Request, Response

from app.api.routers.auth import _send
from app.core.config import settings
from app.core.deps import DbSession, Email, Payments, SessionFactory, Verifier
from app.providers import flutterwave, smileid
from app.providers.ports import PaymentError
from app.services import kyc_service, salary_service, transfer_service
from app.services.auth_service import Outbox

logger = logging.getLogger("paysplit.webhooks")

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/flutterwave")
async def flutterwave_webhook(request: Request, db: DbSession, payments: Payments, background: BackgroundTasks,
                              factory: SessionFactory) -> Response:
    if not flutterwave.verify_webhook(request.headers.get("verif-hash"), settings.flw_webhook_hash):
        logger.warning("Flutterwave webhook rejected: bad or missing verif-hash")
        return Response(status_code=401)

    try:
        payload = json.loads(await request.body())
        if not isinstance(payload, dict):
            raise ValueError
        event = flutterwave.parse_webhook(payload)
    except (ValueError, AttributeError):
        logger.warning("Flutterwave webhook rejected: malformed body")
        return Response(status_code=400)

    provider = payments.by_name("flutterwave")
    if provider is None:
        return Response(status_code=404)

    if event.kind == "charge":
        try:
            outcome = salary_service.handle_flutterwave_charge(db, provider, event, payload)
        except PaymentError as exc:
            # Event stays unprocessed; Flutterwave's retry (or reconciliation) picks it up again.
            logger.warning("Flutterwave charge %s not processed: %s", event.provider_id, exc)
            return Response(status_code=503 if exc.retryable else 200)
        logger.info("Flutterwave charge %s -> %s", event.provider_id, outcome.status)
        transfer_service.schedule(background, factory, payments, outcome.split)
        return Response(status_code=200)

    if event.kind == "transfer":
        try:
            result = transfer_service.handle_webhook(db, provider, event, payload)
        except PaymentError as exc:
            db.rollback()
            logger.warning("Flutterwave transfer %s not processed: %s", event.provider_id, exc)
            return Response(status_code=503 if exc.retryable else 200)
        logger.info("Flutterwave transfer %s (%s) -> %s", event.provider_id, event.raw_status, result)
        return Response(status_code=200)

    logger.info("Flutterwave %s event ignored id=%s", event.kind, event.provider_id)
    return Response(status_code=200)


@router.post("/smileid")
async def smileid_webhook(
    request: Request, db: DbSession, verifier: Verifier, email: Email, background: BackgroundTasks
) -> Response:
    timestamp = request.headers.get("Response-Timestamp")
    if not smileid.verify_signature(
        request.headers.get("Response-Signature"),
        timestamp,
        settings.smile_id_partner_id,
        [settings.smile_id_api_key],
    ):
        logger.warning("Smile ID webhook rejected: bad or missing signature")
        return Response(status_code=401)
    if not smileid.timestamp_is_fresh(timestamp, settings.smile_id_webhook_tolerance_seconds):
        logger.warning("Smile ID webhook rejected: stale timestamp")
        return Response(status_code=401)

    try:
        payload = json.loads(await request.body())
        if not isinstance(payload, dict):
            raise ValueError
    except ValueError:
        return Response(status_code=400)

    provider = verifier.by_name("smileid")
    if provider is None:
        return Response(status_code=404)
    outbox: Outbox = []
    outcome = kyc_service.handle_webhook(db, provider, payload, outbox)
    _send(background, email, outbox)
    logger.info("Smile ID webhook %s", outcome)
    return Response(status_code=200)
