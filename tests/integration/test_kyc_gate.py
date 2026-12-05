from app.core.deps import KycApprovedUser
from app.main import app
from tests.integration.test_auth import bearer, error_code, verified_tokens
from tests.integration.test_kyc import start_job


@app.get("/_test/kyc-gated", include_in_schema=False)
def _gated(user: KycApprovedUser) -> dict:
    return {"ok": True}


def test_gate_blocks_until_kyc_approved(client, outbox, kyc_provider):
    headers = bearer(verified_tokens(client, outbox)["access_token"])
    r = client.get("/_test/kyc-gated", headers=headers)
    assert r.status_code == 403 and error_code(r) == "KYC_REQUIRED"
    assert r.json()["error"]["details"] == {"kyc_status": "not_started"}

    start_job(client, headers)
    r = client.get("/_test/kyc-gated", headers=headers)
    assert r.status_code == 403 and r.json()["error"]["details"] == {"kyc_status": "pending_review"}

    kyc_provider.verdicts["job-1"] = "clear"
    client.get("/kyc/status", headers=headers)
    assert client.get("/_test/kyc-gated", headers=headers).status_code == 200
