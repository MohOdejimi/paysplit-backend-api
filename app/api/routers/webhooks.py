import json
import logging

from fastapi import APIRouter, BackgroundTasks, Request, Response

from app.api.routers.auth import _send
from app.core.config import settings
from app.core.deps import DbSession, Email, Verifier
from app.providers import flutterwave, smileid
from app.services import kyc_service
from app.services.auth_service import Outbox

logger = logging.getLogger("paysplit.webhooks")

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/flutterwave")
async def flutterwave_webhook(request: Request) -> Response:
    if not flutterwave.verify_webhook(
        request.headers.get("verif-hash"), settings.flw_webhook_hash
    ):
        logger.warning("Flutterwave webhook rejected: bad or missing verif-hash")
        return Response(status_code=401)

    try:
        payload = json.loads(await request.body())
        event = flutterwave.parse_webhook(payload)
    except (ValueError, AttributeError):
        logger.warning("Flutterwave webhook rejected: malformed body")
        return Response(status_code=400)

    # TODO(phase 4/8): dedupe on provider_id, re-verify via GET /transfers/{id}
    # or /transactions/{id}/verify, then update transfer/pay-in + ledger.
    logger.warning(
        "Flutterwave webhook OK kind=%s id=%s ref=%s status=%s amount_kobo=%s",
        event.kind,
        event.provider_id,
        event.reference,
        event.status,
        event.amount_kobo,
    )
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
