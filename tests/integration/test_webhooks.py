import json
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from app.providers.smileid import compute_signature

FLW_CLIENT = TestClient(app)
FIXTURES = Path(__file__).parent.parent / "fixtures"


def test_flutterwave_webhook_accepts_valid_hash():
    body = (FIXTURES / "flutterwave" / "transfer_failed.json").read_bytes()
    r = FLW_CLIENT.post("/webhooks/flutterwave", content=body, headers={"verif-hash": "test-flw-hash"})
    assert r.status_code == 200


def test_flutterwave_webhook_rejects_bad_hash():
    body = (FIXTURES / "flutterwave" / "transfer_successful.json").read_bytes()
    assert FLW_CLIENT.post("/webhooks/flutterwave", content=body, headers={"verif-hash": "nope"}).status_code == 401
    assert FLW_CLIENT.post("/webhooks/flutterwave", content=body).status_code == 401


def test_flutterwave_webhook_rejects_malformed_body():
    r = FLW_CLIENT.post("/webhooks/flutterwave", content=b"not json", headers={"verif-hash": "test-flw-hash"})
    assert r.status_code == 400


def test_smileid_webhook_signature(client):
    fixture = json.loads((FIXTURES / "smileid" / "biometric_kyc_clear_none.json").read_text())
    body = json.dumps(fixture["body"])
    ts = datetime.now(UTC).isoformat()
    good = {"Response-Timestamp": ts, "Response-Signature": compute_signature(ts, "1234", "test-smile-key")}
    assert client.post("/webhooks/smileid", content=body, headers=good).status_code == 200
    bad = {"Response-Timestamp": ts, "Response-Signature": "forged"}
    assert client.post("/webhooks/smileid", content=body, headers=bad).status_code == 401
