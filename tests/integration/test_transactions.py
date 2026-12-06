import csv
import io
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from tests.integration.test_auth import error_code
from tests.integration.test_salary_account import account, admin, approved, count, headers  # noqa: F401
from tests.integration.test_splits import NAIRA, brief, pay  # noqa: F401

LAGOS = ZoneInfo("Africa/Lagos")


def txns(client, h, **params):
    r = client.get("/transactions", params=params, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def test_history_after_a_split(client, approved, admin, brief, payment_provider):  # noqa: F811
    pay(client, admin, 600_000 * NAIRA, tx="tx-hist")
    page = txns(client, approved)
    by_type = {}
    for t in page["items"]:
        by_type.setdefault(t["type"], []).append(t)
    assert len(by_type["salary_received"]) == 1 and by_type["salary_received"][0]["direction"] == "in"
    assert sorted(t["destination"]["name"] for t in by_type["wallet_allocation"]) == ["Japa", "Rent", "Savings"]
    [send] = by_type["beneficiary_transfer"]
    assert (send["status"], send["direction"], send["destination"]["name"]) == ("processing", "out", "Pastor Bright")
    assert send["description"] == "Transfer to Pastor Bright"

    detail = client.get(f"/transactions/{send['id']}", headers=approved).json()
    assert detail["rule_name"] == "Pastor" and detail["split_reference"].startswith("spl_")
    assert detail["reference"].startswith("ps_") and detail["transfer_id"]

    assert [t["type"] for t in txns(client, approved, type="beneficiary_transfer")["items"]] == ["beneficiary_transfer"]
    assert len(txns(client, approved, status="processing")["items"]) == 1
    assert len(txns(client, approved, status="success")["items"]) == 4
    assert [t["destination"]["name"] for t in txns(client, approved, wallet_id=brief["Savings"])["items"]] == ["Savings"]
    assert len(txns(client, approved, beneficiary_id=brief["Pastor"])["items"]) == 1
    assert [t["destination"]["name"] for t in txns(client, approved, q="japa")["items"]] == ["Japa"]
    assert len(txns(client, approved, q="pastor")["items"]) == 1
    tomorrow = (datetime.now(LAGOS) + timedelta(days=1)).date().isoformat()
    assert txns(client, approved, **{"from": tomorrow})["items"] == []


def test_cursor_pagination(client, approved, admin, brief):  # noqa: F811
    pay(client, admin, 600_000 * NAIRA, tx="tx-page")
    seen, cursor = [], None
    while True:
        page = txns(client, approved, limit=2, **({"cursor": cursor} if cursor else {}))
        seen += [t["id"] for t in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen) == len(set(seen)) == 5
    assert seen == [t["id"] for t in txns(client, approved, limit=100)["items"]]
    r = client.get("/transactions?cursor=nope", headers=approved)
    assert r.status_code == 422 and error_code(r) == "INVALID_CURSOR"


def test_failed_transfer_shows_the_money_coming_back(client, approved, admin, brief, payment_provider):  # noqa: F811
    pay(client, admin, 600_000 * NAIRA, tx="tx-fail")
    send = txns(client, approved, type="beneficiary_transfer")["items"][0]
    transfer_id = client.get(f"/transactions/{send['id']}", headers=approved).json()["transfer_id"]
    r = client.post(f"/admin/transfers/{transfer_id}/simulate", json={"outcome": "failed"}, headers=admin)
    assert r.status_code == 200, r.text
    [back] = txns(client, approved, type="transfer_reversal")["items"]
    assert back["direction"] == "in" and back["amount"]["amount"] == 50_000 * NAIRA
    assert back["description"].startswith("Returned from Pastor Bright")
    failed = client.get(f"/transactions/{send['id']}", headers=approved).json()
    assert failed["status"] == "failed" and failed["failure_reason"]


def test_other_users_transactions_are_hidden(client, outbox, approved, admin, brief):  # noqa: F811
    from tests.integration.test_auth import verified_tokens
    pay(client, admin, 600_000 * NAIRA, tx="tx-idor")
    tid = txns(client, approved)["items"][0]["id"]
    other = {"Authorization": f"Bearer {verified_tokens(client, outbox, 'eve@paysplit.dev')['access_token']}"}
    assert txns(client, other)["items"] == []
    for path in (f"/transactions/{tid}", f"/transactions/{tid}/receipt"):
        r = client.get(path, headers=other)
        assert r.status_code == 404 and error_code(r) == "TRANSACTION_NOT_FOUND"


def test_receipts(client, approved, admin, brief):  # noqa: F811
    pay(client, admin, 600_000 * NAIRA, tx="tx-rcpt")
    tid = txns(client, approved, type="salary_received")["items"][0]["id"]
    receipt = client.get(f"/transactions/{tid}/receipt", headers=approved).json()
    assert receipt["receipt_number"].startswith("PSR-") and receipt["customer_name"] == "Ada Lovelace"
    assert receipt["transaction"]["amount"]["formatted"] == "₦600,000.00"
    pdf = client.get(f"/transactions/{tid}/receipt?format=pdf", headers=approved)
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF")


def test_statement_reconciles(client, approved, admin, brief):  # noqa: F811
    pay(client, admin, 600_000 * NAIRA, tx="tx-stmt")
    today = datetime.now(LAGOS).date().isoformat()
    s = client.get("/statements", params={"from": today, "to": today}, headers=approved).json()
    sections = {x["name"]: x for x in s["sections"]}
    salary = sections["Salary account"]
    assert (salary["opening"]["amount"], salary["credits"]["amount"], salary["debits"]["amount"],
            salary["closing"]["amount"]) == (0, 600_000 * NAIRA, 410_000 * NAIRA, 190_000 * NAIRA)
    assert salary["lines"][-1]["balance"]["amount"] == 190_000 * NAIRA
    assert sections["Savings"]["closing"]["amount"] == 60_000 * NAIRA
    assert all(x["reconciles"] for x in s["sections"])

    # A later range opens with the closing balance.
    tomorrow = (datetime.now(LAGOS) + timedelta(days=1)).date().isoformat()
    later = client.get("/statements", params={"from": tomorrow, "to": tomorrow}, headers=approved).json()
    assert {x["name"]: x["opening"]["amount"] for x in later["sections"]}["Salary account"] == 190_000 * NAIRA

    r = client.get("/statements", params={"from": today, "to": today, "format": "csv"}, headers=approved)
    assert r.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(r.text)))
    assert ["Salary account", "0.00", "600000.00", "410000.00", "190000.00"] in rows
    pdf = client.get("/statements", params={"format": "pdf"}, headers=approved)
    assert pdf.content.startswith(b"%PDF")
    bad = client.get("/statements", params={"from": tomorrow, "to": today}, headers=approved)
    assert bad.status_code == 422 and error_code(bad) == "INVALID_DATE_RANGE"
    assert error_code(client.get("/statements?currency=XXX", headers=approved)) == "UNSUPPORTED_CURRENCY"


def test_dashboard(client, approved, admin, brief):  # noqa: F811
    before = client.get("/dashboard", headers=approved).json()
    assert before["can_run_now"] is False and before["run_now_blocked_reason"] == "no_unallocated_funds"
    pay(client, admin, 600_000 * NAIRA, tx="tx-dash")
    d = client.get("/dashboard", headers=approved).json()
    assert d["salary_account"]["account_number"]
    assert d["period"]["salary_received"]["amount"] == 600_000 * NAIRA
    assert d["period"]["total_allocated"]["amount"] == 410_000 * NAIRA
    assert d["remaining_salary"]["amount"] == 190_000 * NAIRA
    assert d["total_wallet_balance"]["amount"] == 360_000 * NAIRA
    assert d["pending_transfers"]["amount"] == 50_000 * NAIRA
    assert d["active_rules"] == 4 and d["can_run_now"] is True
    assert len(d["wallets"]) == 3 and len(d["recent_splits"]) == 1 and len(d["recent_transactions"]) == 5


def test_data_export(client, approved, admin, brief):  # noqa: F811
    pay(client, admin, 600_000 * NAIRA, tx="tx-export")
    r = client.get("/me/export", headers=approved)
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    data = r.json()
    assert data["profile"]["email"] == "ada@paysplit.dev" and "password_hash" not in data["profile"]
    assert len(data["wallets"]) == 3 and len(data["transactions"]) == 5 and len(data["transfers"]) == 1
    assert all("token_hash" not in s for s in data["sessions"])
    assert all("id_number_encrypted" not in k for k in data["kyc_verifications"])
    assert "0690000032" in r.text  # the user's own beneficiary details are theirs to export
