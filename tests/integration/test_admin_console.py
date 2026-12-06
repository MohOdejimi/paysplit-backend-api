from sqlalchemy import select

from app.db.models import AuditLog
from tests.integration.test_auth import error_code, verified_tokens
from tests.integration.test_salary_account import account, admin, approved, count, headers  # noqa: F401
from tests.integration.test_splits import NAIRA, brief, pay  # noqa: F401


def ada(client, admin):  # noqa: F811
    [user] = client.get("/admin/users", params={"q": "ada@"}, headers=admin).json()["items"]
    return user


def test_admin_routes_need_an_admin(client, approved):  # noqa: F811
    for method, path in (("get", "/admin/overview"), ("get", "/admin/users"), ("get", "/admin/salary-transactions"),
                         ("get", "/admin/payins"), ("post", "/admin/payins"), ("patch", "/admin/me")):
        assert client.request(method, path, headers=approved, json={}).status_code in (401, 403), path
        assert client.request(method, path, json={}).status_code == 401, path


def test_overview_and_user_list(client, outbox, approved, admin, brief, account):  # noqa: F811
    verified_tokens(client, outbox, "eve@paysplit.dev")
    pay(client, admin, 600_000 * NAIRA, tx="tx-admin-ov")
    o = client.get("/admin/overview", headers=admin).json()
    assert (o["total_users"], o["verified_users"], o["unverified_users"]) == (2, 1, 1)
    assert o["total_confirmed_salary"] == {"NGN": 600_000 * NAIRA} and o["confirmed_payins"] == 1

    users = client.get("/admin/users", headers=admin).json()
    assert users["total"] == 2
    by_email = {u["email"]: u for u in users["items"]}
    assert by_email["ada@paysplit.dev"]["payin_eligible"] is True
    assert by_email["eve@paysplit.dev"]["payin_ineligible_reason"] == "kyc_not_started"
    approved_only = client.get("/admin/users", params={"kyc_status": "approved"}, headers=admin).json()
    assert [u["email"] for u in approved_only["items"]] == ["ada@paysplit.dev"]
    assert client.get("/admin/users", params={"kyc_status": "nope"}, headers=admin).status_code == 422


def test_user_detail_masks_beneficiaries_and_is_audited(client, db, admin, brief):  # noqa: F811
    pay(client, admin, 600_000 * NAIRA, tx="tx-admin-detail")
    user = ada(client, admin)
    r = client.get(f"/admin/users/{user['id']}", headers=admin)
    d = r.json()
    assert d["kyc"]["status"] == "approved" and d["salary_account"]["status"] == "active"
    assert len(d["wallets"]) == 3 and len(d["rules"]) == 4 and len(d["recent_splits"]) == 1
    assert "0690000032" not in r.text and d["beneficiaries"][0]["account_number_masked"].endswith("0032")
    assert "id_number" not in r.text
    assert db.scalar(select(AuditLog).where(AuditLog.action == "admin.user_viewed")) is not None
    missing = client.get("/admin/users/00000000-0000-0000-0000-000000000000", headers=admin)
    assert missing.status_code == 404 and error_code(missing) == "USER_NOT_FOUND"


def test_admin_payin_runs_the_split(client, db, outbox, approved, admin, brief):  # noqa: F811
    user = ada(client, admin)
    r = client.post("/admin/payins", json={"user_id": user["id"], "amount": 600_000 * NAIRA}, headers=admin)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["outcome"] == "recorded" and body["split"]["remaining"]["amount"] == 190_000 * NAIRA
    payment_id = body["payment"]["id"]
    detail = client.get(f"/admin/payins/{payment_id}", headers=admin).json()
    assert len(detail["split"]["items"]) == 4
    assert client.get("/admin/payins", headers=admin).json()["total"] == 1
    assert client.get("/admin/salary-transactions", params={"user_id": user["id"]}, headers=admin).json()["total"] == 1
    assert db.scalar(select(AuditLog).where(AuditLog.action == "admin.payin_created")) is not None

    eve = verified_tokens(client, outbox, "eve@paysplit.dev")
    eve_id = client.get("/me", headers={"Authorization": f"Bearer {eve['access_token']}"}).json()["id"]
    r = client.post("/admin/payins", json={"user_id": eve_id, "amount": 1000}, headers=admin)
    assert r.status_code == 409 and error_code(r) == "USER_NOT_ELIGIBLE"
    assert r.json()["error"]["details"]["reason"] == "kyc_not_started"


def test_admin_profile_and_password_reset(client, outbox, approved, admin):  # noqa: F811
    r = client.patch("/admin/me", json={"first_name": "Grace"}, headers=admin)
    assert r.status_code == 200 and r.json()["first_name"] == "Grace"
    admin_email = r.json()["email"]
    before = len(outbox.sent)
    assert client.post("/admin/auth/password/forgot", json={"email": "ada@paysplit.dev"}).status_code == 202
    assert len(outbox.sent) == before  # customers don't get admin reset codes
    assert client.post("/admin/auth/password/forgot", json={"email": admin_email}).status_code == 202
    code = outbox.last_code(admin_email)
    r = client.post("/admin/auth/password/reset",
                    json={"email": admin_email, "code": code, "new_password": "N3w-Adm1n-Pass!",
                          "confirm_new_password": "N3w-Adm1n-Pass!"})
    assert r.status_code == 200, r.text
    assert client.post("/admin/auth/login",
                       json={"email": admin_email, "password": "N3w-Adm1n-Pass!"}).status_code == 200
