import pytest
from sqlalchemy import select

from app.db.models import User
from app.domain.money import Money
from app.services import ledger_service
from tests.integration.test_auth import error_code
from tests.integration.test_salary_account import approved, headers  # noqa: F401


def fund(db, wallet_id, salary=100_000_00, to_wallet=0):
    user = db.scalar(select(User))
    ledger_service.record_salary_received(db, user.id, Money(salary, "NGN"), reference=f"t:salary:{wallet_id}")
    if to_wallet:
        ledger_service.allocate_to_wallet(db, user.id, wallet_id, Money(to_wallet, "NGN"),
                                          reference=f"t:alloc:{wallet_id}")
    db.commit()


@pytest.fixture
def wallet(client, approved):  # noqa: F811
    r = client.post("/wallets", json={"name": "Emergency fund", "category": "emergency",
                                      "target_amount": 50_000_00}, headers=approved)
    assert r.status_code == 201, r.text
    return r.json()


def test_create_and_get_wallet(client, approved, wallet):  # noqa: F811
    assert wallet["balance"] == {"amount": 0, "currency": "NGN", "formatted": "₦0.00"}
    assert wallet["target"]["formatted"] == "₦50,000.00" and wallet["progress_percent"] == 0
    assert wallet["recent_activity"] == [] and wallet["linked_rule"] is None
    got = client.get(f"/wallets/{wallet['id']}", headers=approved).json()
    assert got["name"] == "Emergency fund" and got["category"] == "emergency"
    steps = {s["key"]: s["complete"] for s in client.get("/me/onboarding", headers=approved).json()["steps"]}
    assert steps["create_wallet"] is True


def test_wallet_requires_kyc_and_validates(client, headers, approved):  # noqa: F811
    for body in ({"name": ""}, {"name": "x", "category": "yachts"}, {"name": "x", "target_amount": 0},
                 {"name": "x", "currency": "USD"}):
        assert client.post("/wallets", json=body, headers=approved).status_code == 422


def test_wallet_kyc_gate(client, headers):  # noqa: F811
    r = client.post("/wallets", json={"name": "Rent"}, headers=headers)
    assert r.status_code == 403 and error_code(r) == "KYC_REQUIRED"


def test_wallet_names_unique_per_user_case_insensitive(client, approved, wallet):  # noqa: F811
    r = client.post("/wallets", json={"name": "EMERGENCY FUND"}, headers=approved)
    assert r.status_code == 409 and error_code(r) == "WALLET_NAME_TAKEN"
    other = client.post("/wallets", json={"name": "Rent"}, headers=approved).json()
    r = client.patch(f"/wallets/{other['id']}", json={"name": "emergency fund"}, headers=approved)
    assert r.status_code == 409


def test_list_filter_and_paginate(client, approved, wallet):  # noqa: F811
    for name in ("Rent", "School fees", "Japa"):
        client.post("/wallets", json={"name": name, "category": "rent" if name == "Rent" else "other"},
                    headers=approved)
    page = client.get("/wallets?page=2&page_size=3", headers=approved).json()
    assert page["total"] == 4 and len(page["items"]) == 1 and page["items"][0]["name"] == "Japa"
    rent = client.get("/wallets?category=rent", headers=approved).json()
    assert [w["name"] for w in rent["items"]] == ["Rent"]
    assert client.get("/wallets?page_size=101", headers=approved).status_code == 422


def test_update_wallet(client, approved, wallet):  # noqa: F811
    r = client.patch(f"/wallets/{wallet['id']}", json={"name": "Rainy day", "target_amount": None},
                     headers=approved)
    assert r.status_code == 200 and r.json()["name"] == "Rainy day" and r.json()["target"] is None
    assert r.json()["progress_percent"] is None
    assert client.patch(f"/wallets/{wallet['id']}", json={"name": None}, headers=approved).status_code == 422


def test_balance_progress_activity_and_move_back(client, db, approved, wallet):  # noqa: F811
    fund(db, wallet["id"], to_wallet=20_000_00)
    detail = client.get(f"/wallets/{wallet['id']}", headers=approved).json()
    assert detail["balance"]["amount"] == 20_000_00 and detail["progress_percent"] == 40.0
    assert detail["total_allocated"]["amount"] == 20_000_00
    assert [a["type"] for a in detail["recent_activity"]] == ["wallet_allocation"]

    body = {"amount": 5_000_00, "idempotency_key": "move-0001"}
    first = client.post(f"/wallets/{wallet['id']}/move-to-salary", json=body, headers=approved)
    assert first.status_code == 200, first.text
    assert first.json()["wallet_balance"]["amount"] == 15_000_00
    assert first.json()["salary_balance"]["amount"] == 85_000_00
    replay = client.post(f"/wallets/{wallet['id']}/move-to-salary", json=body, headers=approved).json()
    assert replay["entry_id"] == first.json()["entry_id"] and replay["wallet_balance"]["amount"] == 15_000_00
    conflict = client.post(f"/wallets/{wallet['id']}/move-to-salary", json={**body, "amount": 1}, headers=approved)
    assert conflict.status_code == 409 and error_code(conflict) == "LEDGER_REFERENCE_CONFLICT"

    too_much = client.post(f"/wallets/{wallet['id']}/move-to-salary",
                           json={"amount": 15_000_01, "idempotency_key": "move-0002"}, headers=approved)
    assert too_much.status_code == 422 and error_code(too_much) == "INSUFFICIENT_FUNDS"

    txns = client.get(f"/wallets/{wallet['id']}/transactions", headers=approved).json()
    assert txns["total"] == 2
    assert [(t["type"], t["amount"]["amount"]) for t in txns["items"]] == [("wallet_to_salary", -5_000_00),
                                                                          ("wallet_allocation", 20_000_00)]
    assert client.get(f"/wallets/{wallet['id']}", headers=approved).json()["total_moved_back"]["amount"] == 5_000_00


def test_delete_blocked_until_empty_then_soft_deleted(client, db, approved, wallet):  # noqa: F811
    fund(db, wallet["id"], to_wallet=1_000_00)
    r = client.delete(f"/wallets/{wallet['id']}", headers=approved)
    assert r.status_code == 409 and error_code(r) == "WALLET_NOT_EMPTY"
    client.post(f"/wallets/{wallet['id']}/move-to-salary", json={"amount": 1_000_00, "idempotency_key": "empty-it"},
                headers=approved)
    assert client.delete(f"/wallets/{wallet['id']}", headers=approved).status_code == 204
    assert client.get(f"/wallets/{wallet['id']}", headers=approved).status_code == 404
    assert client.get("/wallets", headers=approved).json()["total"] == 0
    # Name is free again, history (ledger) is kept.
    assert client.post("/wallets", json={"name": "Emergency fund"}, headers=approved).status_code == 201
