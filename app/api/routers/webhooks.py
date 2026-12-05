import json
import logging

from fastapi import APIRouter, Request, Response

from app.core.config import settings
from app.providers import flutterwave, smileid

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
async def smileid_webhook(request: Request) -> Response:
    if not smileid.verify_signature(
        request.headers.get("Response-Signature"),
        request.headers.get("Response-Timestamp"),
        settings.smile_id_partner_id,
        [settings.smile_id_api_key],
    ):
        logger.warning("Smile ID webhook rejected: bad or missing signature")
        return Response(status_code=401)

    try:
        payload = json.loads(await request.body())
    except ValueError:
        return Response(status_code=400)

    # TODO(phase 3): re-fetch the job from Smile ID before updating KYC state.
    job_id = (payload.get("partner_params") or {}).get("job_id")
    logger.warning(
        "Smile ID webhook OK job=%s status=%s -> %s",
        job_id,
        payload.get("status"),
        smileid.map_status(payload.get("status")),
    )
    return Response(status_code=200)
