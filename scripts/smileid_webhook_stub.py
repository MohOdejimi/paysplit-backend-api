import json
import os
from pathlib import Path

import usesmileid
from dotenv import load_dotenv
from fastapi import FastAPI, Request, Response

from app.providers.smileid import map_status, verify_signature

load_dotenv()
PARTNER_ID = os.environ["SMILE_ID_PARTNER_ID"]
API_KEY = os.environ["SMILE_ID_API_KEY"]
FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "smileid"

smile = usesmileid.Client(partner_id=PARTNER_ID, api_key=API_KEY, environment="sandbox")
app = FastAPI()


@app.post("/webhooks/smileid")
async def smileid_webhook(request: Request) -> Response:
    raw = await request.body()
    signature = request.headers.get("Response-Signature")
    timestamp = request.headers.get("Response-Timestamp")

    if not verify_signature(signature, timestamp, PARTNER_ID, [API_KEY]):
        print("REJECTED: bad or missing Response-Signature")
        return Response(status_code=401)

    payload = json.loads(raw)
    status = payload.get("status")
    reason = payload.get("reason") or "none"
    job_id = (payload.get("partner_params") or {}).get("job_id")
    print(f"SIGNATURE OK  job={job_id}  status={status}  reason={reason}  -> {map_status(status)}")

    if job_id:
        try:
            confirmed = smile.verifications.retrieve(job_id)
            print(f"RE-FETCHED    job={job_id}  {confirmed.status}: {confirmed.message}")
        except Exception as exc:  # spike only: just report
            print(f"RE-FETCH FAILED: {exc}")

    FIXTURES.mkdir(parents=True, exist_ok=True)
    out = FIXTURES / f"biometric_kyc_{status}_{reason}.json"
    out.write_text(
        json.dumps(
            {
                "headers": {"Response-Signature": signature, "Response-Timestamp": timestamp},
                "body": payload,
            },
            indent=2,
        )
    )
    print(f"SAVED         {out.relative_to(FIXTURES.parents[2])}")
    return Response(status_code=200)
