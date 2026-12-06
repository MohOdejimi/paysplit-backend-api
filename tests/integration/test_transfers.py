import json
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.core.config import settings
from app.db.base import utcnow
from app.db.models import ReconciliationIssue, Transfer
from app.providers.ports import PaymentError
from tests.integration.test_auth import bearer, verified_tokens
from tests.integration.test_salary_account import account, admin, approved, headers  # noqa: F401
from tests.integration.test_splits import NAIRA, brief, pay  # noqa: F401

HASH = {"verif-hash": "test-flw-hash"}


@pytest.fixture
def paid(client, admin, brief):  # noqa: F811
    """The brief's ₦600k split: ₦50k to Pastor is reserved and sent to the provider."""
    return pay(client, admin, 600_000 * NAIRA, tx="tx-dec")


def only_transfer(db) -> Transfer:
    db.expire_all()
    return db.scalars(select(Transfer)).one()


def webhook(client, t: Transfer, status: str):
    body = {"event": "transfer.completed", "data": {"id": int(t.provider_transfer_id), "reference": t.reference,
                                                    "status": status, "amount": t.amount / 100, "currency": "NGN"}}
    return client.post("/webhooks/flutterwave", content=json.dumps(body), headers=HASH)


def salary(client, h):
    return client.get("/salary-account", headers=h).json()["balance"]["amount"]


def split_status(client, h, paid):
    return client.get(f"/splits/{paid['split_execution_id']}", headers=h).json()["status"]


def integrity_ok(client, admin):  # noqa: F811
    return client.get("/admin/ledger/integrity", headers=admin).json()["ok"]


def make_due(db, **extra):
    db.execute(update(Transfer).values(next_attempt_at=utcnow() - timedelta(seconds=1), **extra))
    db.commit()


def test_split_sends_the_transfer_once(client, db, approved, admin, paid, payment_provider):  # noqa: F811
    t = only_transfer(db)
    assert t.status == "processing" and t.attempts == 1 and payment_provider.initiate_calls == 1
    assert t.provider_transfer_id and t.amount == 50_000 * NAIRA and t.provider == "flutterwave"
    body = client.get("/transfers", headers=approved).json()
    assert body["total"] == 1 and body["items"][0]["account_number_masked"].endswith("0032")
    detail = client.get(f"/transfers/{t.id}", headers=approved).json()
    assert [(a["action"], a["outcome"]) for a in detail["attempt_log"]] == [("initiate", "ok")]
    assert detail["split_execution_id"] == paid["split_execution_id"]
    # Already processing: running the dispatcher again sends nothing.
    assert client.post("/admin/transfers/process", headers=admin).json()["counts"] == {}
    assert payment_provider.initiate_calls == 1


def test_success_webhook_settles_and_completes_split(client, db, approved, admin, paid,  # noqa: F811
                                                     payment_provider):
    t = only_transfer(db)
    payment_provider.settle(t.reference, "succeeded", "SUCCESSFUL")
    assert webhook(client, t, "SUCCESSFUL").status_code == 200
    t = only_transfer(db)
    assert t.status == "success" and t.settle_entry_id and t.completed_at
    assert split_status(client, approved, paid) == "successful"
    assert salary(client, approved) == 190_000 * NAIRA
    assert integrity_ok(client, admin)


def test_failed_webhook_returns_money_to_salary(client, db, approved, admin, paid, payment_provider):  # noqa: F811
    t = only_transfer(db)
    payment_provider.settle(t.reference, "failed", "FAILED")
    assert webhook(client, t, "FAILED").status_code == 200
    t = only_transfer(db)
    assert t.status == "failed" and t.return_entry_id
    split = client.get(f"/splits/{paid['split_execution_id']}", headers=approved).json()
    assert split["status"] == "partially_completed"
    assert split["items"][2]["status"] == "failed" and split["items"][2]["reason"] == "transfer_failed"
    assert salary(client, approved) == 240_000 * NAIRA
    assert integrity_ok(client, admin)


def test_replays_and_out_of_order_events_never_regress(client, db, approved, admin, paid,  # noqa: F811
                                                       payment_provider):
    t = only_transfer(db)
    payment_provider.settle(t.reference, "succeeded", "SUCCESSFUL")
    assert webhook(client, t, "SUCCESSFUL").status_code == 200
    assert webhook(client, t, "SUCCESSFUL").status_code == 200  # replay
    assert webhook(client, t, "PENDING").status_code == 200  # late, out of order
    assert only_transfer(db).status == "success"
    assert salary(client, approved) == 190_000 * NAIRA

    # A reversal after success is its own event: the money comes back once.
    payment_provider.settle(t.reference, "reversed", "REVERSED")
    assert webhook(client, t, "REVERSED").status_code == 200
    assert webhook(client, t, "REVERSED").status_code == 200
    t = only_transfer(db)
    assert t.status == "reversed" and t.settle_entry_id and t.return_entry_id
    assert salary(client, approved) == 240_000 * NAIRA
    assert integrity_ok(client, admin)


def test_webhook_status_is_checked_with_the_provider(client, db, approved, paid, payment_provider):  # noqa: F811
    t = only_transfer(db)
    # Body claims success but the provider still says pending: ask Flutterwave to retry later.
    assert webhook(client, t, "SUCCESSFUL").status_code == 503
    assert only_transfer(db).status == "processing"
    payment_provider.settle(t.reference, "succeeded", "SUCCESSFUL")
    assert webhook(client, t, "SUCCESSFUL").status_code == 200
    assert only_transfer(db).status == "success"


def test_unknown_transfer_webhook_is_ignored(client, paid):
    body = {"event": "transfer.completed", "data": {"id": 1, "reference": "ps_nope", "status": "SUCCESSFUL"}}
    assert client.post("/webhooks/flutterwave", content=json.dumps(body), headers=HASH).status_code == 200


def test_lost_response_is_looked_up_not_resent(client, db, approved, admin, brief, payment_provider):  # noqa: F811
    payment_provider.lose_next_response = True
    pay(client, admin, 600_000 * NAIRA, tx="tx-dec")
    t = only_transfer(db)
    assert t.status == "retrying" and t.attempts == 1 and t.next_attempt_at
    assert client.post("/admin/transfers/process", headers=admin).json()["counts"] == {}  # backoff not over
    make_due(db)
    assert client.post("/admin/transfers/process", headers=admin).json()["counts"] == {"processing": 1}
    t = only_transfer(db)
    assert t.status == "processing" and t.provider_transfer_id
    assert payment_provider.initiate_calls == 1 and len(payment_provider.transfers) == 1


def test_gives_up_after_three_attempts_and_releases(client, db, approved, admin, brief,  # noqa: F811
                                                    payment_provider):
    payment_provider.initiate_errors = [PaymentError("Flutterwave HTTP 502", retryable=True)] * 3
    pay(client, admin, 600_000 * NAIRA, tx="tx-dec")
    for expected_attempts in (2, 3):
        make_due(db)
        client.post("/admin/transfers/process", headers=admin)
        assert only_transfer(db).attempts == expected_attempts
    make_due(db)
    client.post("/admin/transfers/process", headers=admin)
    t = only_transfer(db)
    assert t.status == "failed" and t.attempts == 3 and "gave up" in t.last_error
    assert payment_provider.initiate_calls == 3
    assert salary(client, approved) == 240_000 * NAIRA
    assert integrity_ok(client, admin)


def test_rejected_transfer_fails_without_retry(client, db, approved, admin, brief, payment_provider):  # noqa: F811
    payment_provider.initiate_errors = [PaymentError("Insufficient balance", retryable=False, status_code=400)]
    pay(client, admin, 600_000 * NAIRA, tx="tx-dec")
    t = only_transfer(db)
    assert t.status == "failed" and t.last_error == "Insufficient balance"
    assert salary(client, approved) == 240_000 * NAIRA


def test_kyc_transfer_limit(client, db, approved, admin, brief, payment_provider, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "kyc_tier1_per_transfer_limit_kobo", 10_000 * NAIRA)
    pay(client, admin, 600_000 * NAIRA, tx="tx-dec")
    t = only_transfer(db)
    assert t.status == "failed" and t.last_error == "over_per_transfer_limit"
    assert payment_provider.initiate_calls == 0


def test_admin_simulated_outcome_and_privacy(client, db, outbox, approved, admin, paid):  # noqa: F811
    t = only_transfer(db)
    r = client.post(f"/admin/transfers/{t.id}/simulate", json={"outcome": "success"}, headers=admin)
    assert r.status_code == 200 and r.json()["changed"] and r.json()["transfer"]["status"] == "success"
    r = client.post(f"/admin/transfers/{t.id}/simulate", json={"outcome": "success"}, headers=admin)
    assert not r.json()["changed"]  # already settled
    assert split_status(client, approved, paid) == "successful"
    r = client.post(f"/admin/transfers/{t.id}/simulate", json={"outcome": "reversed"}, headers=admin)
    assert r.json()["changed"] and r.json()["transfer"]["status"] == "reversed"
    assert split_status(client, approved, paid) == "partially_completed"
    assert salary(client, approved) == 240_000 * NAIRA
    assert client.post(f"/transfers/{t.id}/simulate", headers=approved).status_code in (404, 405)
    assert client.post(f"/admin/transfers/{t.id}/simulate", json={"outcome": "success"},
                       headers=approved).status_code in (401, 403)
    other = bearer(verified_tokens(client, outbox, "eve@paysplit.dev")["access_token"])
    assert client.get(f"/transfers/{t.id}", headers=other).status_code == 404
    assert client.get("/transfers", headers=other).json()["total"] == 0


def test_reconciliation_fixes_missed_webhooks_and_flags_the_rest(client, db, approved, admin, paid,  # noqa: F811
                                                                  payment_provider):
    t = only_transfer(db)
    payment_provider.settle(t.reference, "succeeded", "SUCCESSFUL")  # webhook never arrives
    old = utcnow() - timedelta(hours=1)
    db.execute(update(Transfer).values(updated_at=old))
    db.commit()
    counts = client.post("/admin/reconciliation/run", headers=admin).json()["counts"]
    assert counts["transfers_fixed"] == 1
    assert only_transfer(db).status == "success"
    assert split_status(client, approved, paid) == "successful"

    # Provider later shows a different amount for the same transfer: flagged, not changed.
    from dataclasses import replace
    payment_provider.transfers[t.reference] = replace(payment_provider.transfers[t.reference], amount=1)
    client.post("/admin/reconciliation/run", headers=admin)
    issues = client.get("/admin/reconciliation", headers=admin).json()
    assert [i["kind"] for i in issues["items"]] == ["transfer_amount_mismatch"]
    issue_id = issues["items"][0]["id"]
    r = client.post(f"/admin/reconciliation/{issue_id}/resolve", json={"note": "Checked with Flutterwave"},
                    headers=admin)
    assert r.status_code == 200 and r.json()["resolved_at"]
    assert client.get("/admin/reconciliation", headers=admin).json()["total"] == 0
    assert db.scalar(select(ReconciliationIssue.occurrences)) == 1


def test_reconciliation_flags_a_transfer_the_provider_never_saw(client, db, admin, paid, payment_provider):  # noqa: F811
    payment_provider.transfers.clear()
    db.execute(update(Transfer).values(updated_at=utcnow() - timedelta(hours=1)))
    db.commit()
    client.post("/admin/reconciliation/run", headers=admin)
    kinds = [i["kind"] for i in client.get("/admin/reconciliation", headers=admin).json()["items"]]
    assert kinds == ["transfer_missing_at_provider"]
    assert only_transfer(db).status == "processing"
