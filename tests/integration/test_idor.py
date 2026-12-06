"""User B must not see or touch user A's wallets or beneficiaries: every cross-user id is a 404."""
from tests.integration.test_auth import bearer, verified_tokens
from tests.integration.test_beneficiaries import PASTOR
from tests.integration.test_kyc import set_profile, submit_identity, submit_liveness


def approved_user(client, outbox, kyc_provider, email, job, nin):
    h = bearer(verified_tokens(client, outbox, email)["access_token"])
    set_profile(client, h)
    assert submit_identity(client, h, id_number=nin).status_code == 200
    assert submit_liveness(client, h).status_code == 202
    kyc_provider.verdicts[job] = "clear"
    assert client.get("/kyc/status", headers=h).json()["status"] == "approved"
    return h


def test_cross_user_access_is_404(client, outbox, kyc_provider):
    a = approved_user(client, outbox, kyc_provider, "ada@paysplit.dev", "job-1", "12345678901")
    b = approved_user(client, outbox, kyc_provider, "bola@paysplit.dev", "job-2", "10987654321")
    wallet = client.post("/wallets", json={"name": "Rent"}, headers=a).json()["id"]
    ben = client.post("/beneficiaries", json=PASTOR, headers=a).json()["id"]

    requests = [
        ("get", f"/wallets/{wallet}", None), ("patch", f"/wallets/{wallet}", {"name": "Mine"}),
        ("delete", f"/wallets/{wallet}", None), ("get", f"/wallets/{wallet}/transactions", None),
        ("post", f"/wallets/{wallet}/move-to-salary", {"amount": 1, "idempotency_key": "steal-001"}),
        ("get", f"/beneficiaries/{ben}", None), ("patch", f"/beneficiaries/{ben}", {"nickname": "x"}),
        ("delete", f"/beneficiaries/{ben}", None),
    ]
    for method, url, body in requests:
        r = client.request(method, url, json=body, headers=b)
        assert r.status_code == 404, (method, url, r.status_code)
    assert client.get("/wallets", headers=b).json()["total"] == 0
    assert client.get("/beneficiaries", headers=b).json()["total"] == 0
    # Same account can be saved by a different user.
    assert client.post("/beneficiaries", json=PASTOR, headers=b).status_code == 201
    assert client.get(f"/wallets/{wallet}", headers=a).json()["name"] == "Rent"
