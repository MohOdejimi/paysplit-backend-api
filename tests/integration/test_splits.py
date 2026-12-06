import pytest
from sqlalchemy import select

from app.db.models import SplitExecution, Transfer
from tests.integration.test_auth import bearer, error_code, verified_tokens
from tests.integration.test_beneficiaries import PASTOR
from tests.integration.test_salary_account import account, admin, approved, count, headers  # noqa: F401
from tests.integration.test_split_rules import make

NAIRA = 100
KEY = {"Idempotency-Key": "run-now-0001"}


def pay(client, admin, amount, tx=None):  # noqa: F811
    body = {"email": "ada@paysplit.dev", "amount": amount, **({"transaction_id": tx} if tx else {})}
    r = client.post("/admin/payins/simulate", json=body, headers=admin)
    assert r.status_code == 200, r.text
    return r.json()


def wallet(client, h, name):
    return client.post("/wallets", json={"name": name}, headers=h).json()["id"]


def balance(client, h, wallet_id):
    return client.get(f"/wallets/{wallet_id}", headers=h).json()["balance"]["amount"]


@pytest.fixture
def brief(client, approved, account):  # noqa: F811
    """The brief's example: 10% savings, ₦100k rent, ₦50k to a beneficiary, ₦200k japa."""
    ids = {name: wallet(client, approved, name) for name in ("Savings", "Rent", "Japa")}
    ids["Pastor"] = client.post("/beneficiaries", json=PASTOR, headers=approved).json()["id"]
    make(client, approved, ids["Savings"], value=1000, priority=1, name="Save 10%")
    make(client, approved, ids["Rent"], method="fixed", value=100_000 * NAIRA, priority=2, name="Rent")
    make(client, approved, ids["Pastor"], method="fixed", value=50_000 * NAIRA, priority=3, dtype="beneficiary",
         name="Pastor")
    make(client, approved, ids["Japa"], method="fixed", value=200_000 * NAIRA, priority=4, name="Japa")
    return ids


def test_payin_runs_the_split(client, db, approved, admin, brief):  # noqa: F811
    out = pay(client, admin, 600_000 * NAIRA, tx="tx-dec")
    assert out["salary_balance"]["amount"] == 190_000 * NAIRA and out["split_status"] == "pending"
    assert balance(client, approved, brief["Savings"]) == 60_000 * NAIRA
    assert balance(client, approved, brief["Rent"]) == 100_000 * NAIRA
    assert balance(client, approved, brief["Japa"]) == 200_000 * NAIRA

    split = client.get(f"/splits/{out['split_execution_id']}", headers=approved).json()
    assert split["trigger"] == "auto" and split["total_allocated"]["formatted"] == "₦410,000.00"
    assert [(i["rule_name"], i["status"]) for i in split["items"]] == [
        ("Save 10%", "success"), ("Rent", "success"), ("Pastor", "pending"), ("Japa", "success")]
    pastor = split["items"][2]
    assert pastor["transfer"]["status"] == "processing" and pastor["transfer"]["reference"].startswith("ps_")
    assert pastor["destination"]["name"] == "Pastor Bright"
    db.expire_all()
    transfer = db.scalars(select(Transfer)).one()
    assert (transfer.amount, transfer.account_number) == (50_000 * NAIRA, "0690000032")

    # Replaying the same pay-in neither credits nor splits again.
    assert pay(client, admin, 600_000 * NAIRA, tx="tx-dec")["outcome"] == "duplicate"
    assert count(db, SplitExecution) == 1
    assert client.get("/admin/ledger/integrity", headers=admin).json()["ok"] is True


def test_skip_and_continue_wallet_only(client, approved, admin, account):  # noqa: F811
    big, small = wallet(client, approved, "Big"), wallet(client, approved, "Small")
    make(client, approved, big, method="fixed", value=400 * NAIRA, priority=1, name="Big")
    make(client, approved, wallet(client, approved, "Huge"), method="fixed", value=700 * NAIRA, priority=2,
         name="Huge")
    make(client, approved, small, method="fixed", value=500 * NAIRA, priority=3, name="Small")
    out = pay(client, admin, 1000 * NAIRA)
    split = client.get(f"/splits/{out['split_execution_id']}", headers=approved).json()
    assert split["status"] == "partially_completed"
    assert [(i["status"], i["reason"]) for i in split["items"]] == [
        ("success", None), ("skipped", "insufficient_funds"), ("success", None)]
    assert split["remaining"]["amount"] == 100 * NAIRA and out["salary_balance"]["amount"] == 100 * NAIRA


def test_no_rules_records_a_failed_run(client, approved, admin, account):  # noqa: F811
    out = pay(client, admin, 1000 * NAIRA)
    split = client.get(f"/splits/{out['split_execution_id']}", headers=approved).json()
    assert (split["status"], split["failure_reason"], split["items"]) == ("failed", "no_active_rules", [])
    assert out["salary_balance"]["amount"] == 1000 * NAIRA


def test_one_auto_split_per_cycle_then_run_now(client, approved, admin, account):  # noqa: F811
    savings = wallet(client, approved, "Savings")
    make(client, approved, savings, value=5000, name="Half")
    pay(client, admin, 1000 * NAIRA)
    second = pay(client, admin, 600 * NAIRA)
    assert second["split_execution_id"] is None and second["salary_balance"]["amount"] == 1100 * NAIRA

    preview = client.post("/splits/run-now/preview", headers=approved).json()
    assert preview["salary_amount"]["amount"] == 1100 * NAIRA and preview["items"][0]["allocated"]["amount"] == 550 * NAIRA

    assert client.post("/splits/run-now", headers=approved).status_code == 422  # header required
    r = client.post("/splits/run-now", headers={**approved, **KEY})
    assert r.status_code == 201 and r.json()["trigger"] == "manual"
    again = client.post("/splits/run-now", headers={**approved, **KEY})
    assert again.status_code == 200 and again.json()["id"] == r.json()["id"]
    assert balance(client, approved, savings) == 500 * NAIRA + 550 * NAIRA

    listing = client.get("/splits", headers=approved).json()
    assert listing["total"] == 2 and listing["items"][0]["trigger"] == "manual"
    assert client.get("/splits?trigger=auto", headers=approved).json()["total"] == 1


def test_run_now_guards(client, approved, headers, account):  # noqa: F811
    r = client.post("/splits/run-now", headers={**approved, **KEY})
    assert error_code(r) == "NO_ACTIVE_RULES"
    make(client, approved, wallet(client, approved, "Savings"))
    assert error_code(client.post("/splits/run-now", headers={**approved, **KEY})) == "NO_UNALLOCATED_FUNDS"


def test_run_now_needs_kyc(client, outbox):
    h = bearer(verified_tokens(client, outbox, "bola@paysplit.dev")["access_token"])
    assert error_code(client.post("/splits/run-now", headers={**h, **KEY})) == "KYC_REQUIRED"


def test_history_survives_rule_changes_and_is_private(client, outbox, approved, admin, brief):  # noqa: F811
    out = pay(client, admin, 600_000 * NAIRA)
    rules = client.get("/split-rules", headers=approved).json()["items"]
    savings_rule = next(r for r in rules if r["name"] == "Save 10%")
    client.patch(f"/split-rules/{savings_rule['id']}", json={"name": "Renamed", "percentage_bps": 2000},
                 headers=approved)
    client.delete(f"/split-rules/{savings_rule['id']}", headers=approved)
    item = client.get(f"/splits/{out['split_execution_id']}", headers=approved).json()["items"][0]
    assert (item["rule_name"], item["percentage_bps"], item["allocated"]["amount"]) == (
        "Save 10%", 1000, 60_000 * NAIRA)

    other = bearer(verified_tokens(client, outbox, "bola@paysplit.dev")["access_token"])
    assert client.get(f"/splits/{out['split_execution_id']}", headers=other).status_code == 404
    assert client.get("/splits", headers=other).json()["total"] == 0


def test_beneficiary_with_pending_transfer_cannot_be_deleted(client, approved, admin, brief):  # noqa: F811
    pay(client, admin, 600_000 * NAIRA)
    rule = client.get(f"/beneficiaries/{brief['Pastor']}/rule", headers=approved).json()
    client.delete(f"/split-rules/{rule['id']}", headers=approved)
    r = client.delete(f"/beneficiaries/{brief['Pastor']}", headers=approved)
    assert r.status_code == 409 and error_code(r) == "BENEFICIARY_TRANSFER_IN_FLIGHT"

