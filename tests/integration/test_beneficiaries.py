import pytest

from app.providers.ports import PaymentError
from tests.integration.test_auth import error_code
from tests.integration.test_salary_account import approved, headers  # noqa: F401

PASTOR = {"bank_code": "044", "account_number": "0690000032"}


@pytest.fixture
def beneficiary(client, approved):  # noqa: F811
    r = client.post("/beneficiaries", json={**PASTOR, "nickname": "Pastor", "category": "family"}, headers=approved)
    assert r.status_code == 201, r.text
    return r.json()


def test_banks_are_cached(client, approved, payment_provider):  # noqa: F811
    first = client.get("/banks", headers=approved).json()
    assert {"code": "044", "name": "Access Bank"} in first
    client.get("/banks", headers=approved)
    assert payment_provider.bank_calls == 1


def test_resolve(client, approved, payment_provider):  # noqa: F811
    r = client.post("/beneficiaries/resolve", json=PASTOR, headers=approved)
    assert r.json() == {**PASTOR, "bank_name": "Access Bank", "account_name": "Pastor Bright", "name_verified": True}
    bad = client.post("/beneficiaries/resolve", json={"bank_code": "044", "account_number": "1111111111"},
                      headers=approved)
    assert bad.status_code == 422 and error_code(bad) == "ACCOUNT_RESOLUTION_FAILED"
    unknown = client.post("/beneficiaries/resolve", json={"bank_code": "999", "account_number": "0690000032"},
                          headers=approved)
    assert unknown.status_code == 422 and error_code(unknown) == "BANK_UNKNOWN"
    assert client.post("/beneficiaries/resolve", json={"bank_code": "044", "account_number": "12"},
                       headers=approved).status_code == 422
    payment_provider.resolve_error = PaymentError("down", retryable=True)
    r = client.post("/beneficiaries/resolve", json=PASTOR, headers=approved)
    assert r.status_code == 503 and error_code(r) == "PAYMENT_PROVIDER_UNAVAILABLE"


def test_create_uses_resolved_name_and_masks_number(client, approved, beneficiary):  # noqa: F811
    assert beneficiary["account_name"] == "Pastor Bright" and beneficiary["bank_name"] == "Access Bank"
    assert beneficiary["account_number_masked"] == "******0032" and "account_number" not in beneficiary
    assert beneficiary["linked_rule"] is None and beneficiary["transfers"] == []
    dup = client.post("/beneficiaries", json=PASTOR, headers=approved)
    assert dup.status_code == 409 and error_code(dup) == "BENEFICIARY_EXISTS"


def test_kyc_gate(client, headers):  # noqa: F811
    assert error_code(client.post("/beneficiaries", json=PASTOR, headers=headers)) == "KYC_REQUIRED"


def test_update_re_resolves_on_bank_change(client, approved, beneficiary, payment_provider):  # noqa: F811
    calls = payment_provider.resolve_calls
    r = client.patch(f"/beneficiaries/{beneficiary['id']}", json={"nickname": "Pst B", "category": "personal"},
                     headers=approved)
    assert r.json()["nickname"] == "Pst B" and payment_provider.resolve_calls == calls
    r = client.patch(f"/beneficiaries/{beneficiary['id']}", json={"bank_code": "058", "account_number": "0123456789"},
                     headers=approved)
    assert r.status_code == 200 and r.json()["account_name"] == "Grace Okafor"
    assert r.json()["bank_name"] == "Guaranty Trust Bank" and payment_provider.resolve_calls == calls + 1
    bad = client.patch(f"/beneficiaries/{beneficiary['id']}", json={"account_number": "1111111111"}, headers=approved)
    assert bad.status_code == 422
    assert client.get(f"/beneficiaries/{beneficiary['id']}", headers=approved).json()["account_name"] == "Grace Okafor"


def test_list_search_filter_and_soft_delete(client, approved, beneficiary):  # noqa: F811
    client.post("/beneficiaries", json={"bank_code": "058", "account_number": "0123456789", "category": "rent"},
                headers=approved)
    assert client.get("/beneficiaries", headers=approved).json()["total"] == 2
    assert [b["account_name"] for b in client.get("/beneficiaries?q=grace", headers=approved).json()["items"]] == [
        "Grace Okafor"]
    assert client.get("/beneficiaries?category=family", headers=approved).json()["total"] == 1

    assert client.delete(f"/beneficiaries/{beneficiary['id']}", headers=approved).status_code == 204
    assert client.get(f"/beneficiaries/{beneficiary['id']}", headers=approved).status_code == 404
    assert client.get("/beneficiaries", headers=approved).json()["total"] == 1
    # Can be saved again after deletion.
    assert client.post("/beneficiaries", json=PASTOR, headers=approved).status_code == 201
