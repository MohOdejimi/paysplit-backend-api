import pytest

from tests.integration.test_auth import error_code
from tests.integration.test_beneficiaries import PASTOR
from tests.integration.test_salary_account import approved, headers  # noqa: F401

NAIRA = 100


@pytest.fixture
def wallets(client, approved):  # noqa: F811
    return {name: client.post("/wallets", json={"name": name}, headers=approved).json()["id"]
            for name in ("Savings", "Rent", "Japa", "Spare")}


@pytest.fixture
def pastor(client, approved):  # noqa: F811
    return client.post("/beneficiaries", json=PASTOR, headers=approved).json()["id"]


def make(client, h, dest, method="percentage", value=1000, priority=5, activate=True, dtype="wallet", name="Rule"):
    body = {"name": name, "destination_type": dtype, "destination_id": dest, "method": method, "priority": priority,
            "activate": activate, ("percentage_bps" if method == "percentage" else "fixed_amount"): value}
    return client.post("/split-rules", json=body, headers=h)


def test_create_draft_activate_pause_resume(client, approved, wallets):  # noqa: F811
    r = make(client, approved, wallets["Savings"], activate=False, name="Save 10%")
    assert r.status_code == 201, r.text
    rule = r.json()
    assert rule["status"] == "draft" and rule["percentage"] == "10.00%" and rule["destination"]["name"] == "Savings"
    rid = rule["id"]
    assert client.post(f"/split-rules/{rid}/pause", headers=approved).status_code == 409
    assert client.post(f"/split-rules/{rid}/activate", headers=approved).json()["status"] == "active"
    assert client.post(f"/split-rules/{rid}/pause", headers=approved).json()["status"] == "paused"
    assert client.post(f"/split-rules/{rid}/resume", headers=approved).json()["status"] == "active"
    assert client.get("/split-rules?status=active", headers=approved).json()["total"] == 1
    assert client.get("/split-rules?status=paused", headers=approved).json()["total"] == 0
    steps = {s["key"]: s["complete"] for s in client.get("/me/onboarding", headers=approved).json()["steps"]}
    assert steps["create_split_rule"] is True


def test_method_value_validation(client, approved, wallets):  # noqa: F811
    w = wallets["Savings"]
    base = {"name": "x", "destination_type": "wallet", "destination_id": w}
    for body in ({"method": "fixed", "percentage_bps": 100}, {"method": "percentage", "fixed_amount": 100},
                 {"method": "percentage", "percentage_bps": 0}, {"method": "percentage", "percentage_bps": 10001},
                 {"method": "fixed", "fixed_amount": 100, "percentage_bps": 100},
                 {"method": "fixed", "fixed_amount": 100, "priority": 11}):
        assert client.post("/split-rules", json={**base, **body}, headers=approved).status_code == 422, body


def test_one_rule_per_destination(client, approved, wallets):  # noqa: F811
    first = make(client, approved, wallets["Savings"]).json()
    r = make(client, approved, wallets["Savings"], method="fixed", value=500)
    assert r.status_code == 409 and error_code(r) == "RULE_EXISTS_FOR_DESTINATION"
    assert r.json()["error"]["details"]["existing_rule_id"] == first["id"]
    assert client.delete(f"/split-rules/{first['id']}", headers=approved).status_code == 204
    assert make(client, approved, wallets["Savings"]).status_code == 201


def test_active_percentages_capped_at_100(client, approved, wallets):  # noqa: F811
    assert make(client, approved, wallets["Savings"], value=6000).status_code == 201
    over = make(client, approved, wallets["Rent"], value=4001)
    assert over.status_code == 422 and error_code(over) == "PERCENTAGE_OVER_100"
    assert over.json()["error"]["details"]["available_bps"] == 4000
    assert make(client, approved, wallets["Rent"], value=4000).status_code == 201
    # Drafts don't count, but can't be activated over the cap.
    draft = make(client, approved, wallets["Japa"], value=100, activate=False).json()
    assert error_code(client.post(f"/split-rules/{draft['id']}/activate", headers=approved)) == "PERCENTAGE_OVER_100"
    # Fixed rules never count toward the cap.
    assert make(client, approved, wallets["Spare"], method="fixed", value=1000).status_code == 201


def test_patch_rechecks_cap_and_switches_method(client, approved, wallets):  # noqa: F811
    a = make(client, approved, wallets["Savings"], value=5000).json()
    b = make(client, approved, wallets["Rent"], value=5000).json()
    r = client.patch(f"/split-rules/{b['id']}", json={"percentage_bps": 5001}, headers=approved)
    assert r.status_code == 422 and error_code(r) == "PERCENTAGE_OVER_100"
    r = client.patch(f"/split-rules/{a['id']}", json={"method": "fixed", "fixed_amount": 100_000 * NAIRA,
                                                      "priority": 1, "name": "Rent money"}, headers=approved)
    assert r.status_code == 200 and r.json()["percentage_bps"] is None
    assert r.json()["fixed_amount"]["formatted"] == "₦100,000.00" and r.json()["name"] == "Rent money"
    bad = client.patch(f"/split-rules/{a['id']}", json={"method": "percentage"}, headers=approved)
    assert bad.status_code == 422 and error_code(bad) == "RULE_VALUE_INVALID"
    assert client.patch(f"/split-rules/{a['id']}", json={"destination_id": wallets["Japa"]},
                        headers=approved).json()["destination"]["id"] == wallets["Savings"]


def test_activation_needs_kyc(client, headers):  # noqa: F811
    from tests.integration.test_kyc import set_profile
    set_profile(client, headers)
    r = client.post("/split-rules", json={"name": "x", "destination_type": "wallet",
                                          "destination_id": "00000000-0000-0000-0000-000000000000",
                                          "method": "fixed", "fixed_amount": 1, "activate": True}, headers=headers)
    assert r.status_code == 403 and error_code(r) == "KYC_REQUIRED"


def test_destination_must_be_mine(client, approved, wallets):  # noqa: F811
    r = make(client, approved, "00000000-0000-0000-0000-000000000000")
    assert r.status_code == 404 and error_code(r) == "WALLET_NOT_FOUND"
    r = make(client, approved, wallets["Savings"], dtype="beneficiary")
    assert r.status_code == 404 and error_code(r) == "BENEFICIARY_NOT_FOUND"


def test_preview_brief_example(client, approved, wallets, pastor):  # noqa: F811
    make(client, approved, wallets["Savings"], value=1000, priority=1, name="Save")
    make(client, approved, wallets["Rent"], method="fixed", value=100_000 * NAIRA, priority=2, name="Rent")
    make(client, approved, pastor, method="fixed", value=50_000 * NAIRA, priority=3, dtype="beneficiary",
         name="Pastor")
    make(client, approved, wallets["Japa"], method="fixed", value=200_000 * NAIRA, priority=4, name="Japa")
    make(client, approved, wallets["Spare"], method="fixed", value=300_000 * NAIRA, priority=5, name="Spare")
    make(client, approved, wallets["Spare"], activate=False)  # 409, ignored
    p = client.get(f"/split-rules/preview?amount={600_000 * NAIRA}", headers=approved).json()
    assert [(i["rule_name"], i["status"], i["allocated"]["amount"]) for i in p["items"]] == [
        ("Save", "allocated", 60_000 * NAIRA), ("Rent", "allocated", 100_000 * NAIRA),
        ("Pastor", "allocated", 50_000 * NAIRA), ("Japa", "allocated", 200_000 * NAIRA),
        ("Spare", "skipped", 0)]
    assert p["items"][-1]["reason"] == "insufficient_funds"
    assert p["remaining"]["formatted"] == "₦190,000.00" and p["active_percentage_bps"] == 1000
    assert client.get("/split-rules/preview?amount=0", headers=approved).status_code == 422


def test_linked_rule_and_delete_guards(client, approved, wallets, pastor):  # noqa: F811
    w = wallets["Savings"]
    assert error_code(client.get(f"/wallets/{w}/rule", headers=approved)) == "RULE_NOT_FOUND"
    wr = make(client, approved, w).json()
    br = make(client, approved, pastor, method="fixed", value=500, dtype="beneficiary").json()
    assert client.get(f"/wallets/{w}/rule", headers=approved).json()["id"] == wr["id"]
    assert client.get(f"/wallets/{w}", headers=approved).json()["linked_rule"]["id"] == wr["id"]
    assert client.get(f"/beneficiaries/{pastor}/rule", headers=approved).json()["id"] == br["id"]
    assert client.get(f"/beneficiaries/{pastor}", headers=approved).json()["linked_rule"]["id"] == br["id"]

    assert error_code(client.delete(f"/wallets/{w}", headers=approved)) == "WALLET_HAS_RULE"
    assert error_code(client.delete(f"/beneficiaries/{pastor}", headers=approved)) == "BENEFICIARY_HAS_RULE"
    client.delete(f"/split-rules/{wr['id']}", headers=approved)
    assert client.delete(f"/wallets/{w}", headers=approved).status_code == 204
    assert client.get(f"/split-rules/{wr['id']}", headers=approved).status_code == 404


def test_rule_changes_are_audited(client, db, approved, wallets):  # noqa: F811
    from sqlalchemy import select

    from app.db.models import AuditLog
    rid = make(client, approved, wallets["Savings"], activate=False).json()["id"]
    client.patch(f"/split-rules/{rid}", json={"priority": 2}, headers=approved)
    client.post(f"/split-rules/{rid}/activate", headers=approved)
    client.delete(f"/split-rules/{rid}", headers=approved)
    db.expire_all()
    actions = list(db.scalars(select(AuditLog.action).where(AuditLog.action.like("split_rule.%"))))
    assert sorted(actions) == ["split_rule.activate", "split_rule.created", "split_rule.deleted", "split_rule.updated"]
