import json

import pytest
from sqlalchemy import func, select

from app.db.models import IncomingPayment, JournalEntry, WebhookEvent
from app.providers.ports import PaymentError, VerifiedCharge
from tests.integration.test_auth import PW, bearer, error_code, make_admin, verified_tokens
from tests.integration.test_kyc import NIN, set_profile, start_job

HASH = {"verif-hash": "test-flw-hash"}


@pytest.fixture
def headers(client, outbox):
    return bearer(verified_tokens(client, outbox)["access_token"])


@pytest.fixture
def approved(client, headers, kyc_provider):
    start_job(client, headers)
    kyc_provider.verdicts["job-1"] = "clear"
    assert client.get("/kyc/status", headers=headers).json()["status"] == "approved"
    return headers


@pytest.fixture
def account(client, approved):
    r = client.post("/salary-account", json={"nin": NIN}, headers=approved)
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture
def admin(client, db):
    make_admin(db)
    r = client.post("/admin/auth/login", json={"email": "admin@paysplit.dev", "password": PW})
    return bearer(r.json()["access_token"])


def charge(account_ref, tx_id="285959875", amount=60_000_000, status="succeeded", currency="NGN"):
    return VerifiedCharge(transaction_id=tx_id, status=status, amount=amount, currency=currency, tx_ref=account_ref,
                          flw_ref=f"FLW-{tx_id}", customer_email="ada@paysplit.dev", payer_name="ACME LTD",
                          narration="Dec salary")


def charge_webhook(client, tx_id="285959875", tx_ref="psva_x", amount=600000):
    body = {"event": "charge.completed", "data": {"id": int(tx_id), "tx_ref": tx_ref, "amount": amount,
                                                  "currency": "NGN", "status": "successful"}}
    return client.post("/webhooks/flutterwave", content=json.dumps(body), headers=HASH)


def count(db, model) -> int:
    db.expire_all()
    return db.scalar(select(func.count()).select_from(model))


# ---- salary account ---------------------------------------------------------------------------

def test_salary_account_requires_kyc(client, headers):
    set_profile(client, headers)
    r = client.post("/salary-account", json={"nin": NIN}, headers=headers)
    assert r.status_code == 403 and error_code(r) == "KYC_REQUIRED"


def test_create_salary_account_is_idempotent(client, approved, payment_provider, account):
    assert account["status"] == "active" and account["account_number"] == "0067100155"
    assert account["bank_name"] == "Mock Bank" and account["account_name"] == "Ada Lovelace"
    assert account["balance"] == {"amount": 0, "currency": "NGN", "formatted": "₦0.00"}
    request = payment_provider.requests[0]
    assert request.nin == NIN and request.email == "ada@paysplit.dev" and request.reference.startswith("psva_")

    again = client.post("/salary-account", json={"nin": NIN}, headers=approved)
    assert again.status_code == 200 and again.json()["id"] == account["id"]
    assert len(payment_provider.requests) == 1
    assert client.get("/salary-account", headers=approved).json()["id"] == account["id"]
    steps = {s["key"]: s["complete"] for s in client.get("/me/onboarding", headers=approved).json()["steps"]}
    assert steps["create_salary_account"] is True


def test_salary_account_needs_the_verified_nin(client, approved, payment_provider):
    r = client.post("/salary-account", json={"nin": "10987654321"}, headers=approved)
    assert r.status_code == 422 and error_code(r) == "NIN_MISMATCH"
    assert client.post("/salary-account", json={"nin": "12ab"}, headers=approved).status_code == 422
    assert payment_provider.requests == []


def test_failed_provisioning_can_be_retried(client, approved, payment_provider):
    payment_provider.provision_error = PaymentError("IP not whitelisted", retryable=False, status_code=400)
    r = client.post("/salary-account", json={"nin": NIN}, headers=approved)
    assert r.status_code == 502 and error_code(r) == "SALARY_ACCOUNT_FAILED"
    failed = client.get("/salary-account", headers=approved).json()
    assert failed["status"] == "failed" and failed["failure_reason"] == "IP not whitelisted"

    payment_provider.provision_error = None
    r = client.post("/salary-account", json={"nin": NIN}, headers=approved)
    assert r.status_code == 201 and r.json()["status"] == "active" and r.json()["id"] == failed["id"]


def test_provider_outage_is_503(client, approved, payment_provider):
    payment_provider.provision_error = PaymentError("timeout", retryable=True)
    r = client.post("/salary-account", json={"nin": NIN}, headers=approved)
    assert r.status_code == 503 and error_code(r) == "PAYMENT_PROVIDER_UNAVAILABLE"


def test_get_salary_account_404_before_creation(client, headers):
    r = client.get("/salary-account", headers=headers)
    assert r.status_code == 404 and error_code(r) == "SALARY_ACCOUNT_NOT_FOUND"


# ---- salary date ------------------------------------------------------------------------------

def test_salary_date(client, headers):
    assert error_code(client.get("/me/salary-date/next", headers=headers)) == "SALARY_DAY_NOT_SET"
    r = client.put("/me/salary-date", json={"day": 31, "timezone": "Africa/Lagos"}, headers=headers)
    assert r.status_code == 200 and r.json()["day"] == 31 and r.json()["timezone"] == "Africa/Lagos"
    assert client.get("/me/salary-date/next", headers=headers).json() == r.json()
    assert client.get("/me", headers=headers).json()["expected_salary_day"] == 31
    for body in ({"day": 0}, {"day": 32}, {"day": 5, "timezone": "Mars/Base"}):
        assert client.put("/me/salary-date", json=body, headers=headers).status_code == 422


# ---- pay-in webhook ---------------------------------------------------------------------------

def _ref(db):
    from app.db.models import SalaryAccount
    return db.scalar(select(SalaryAccount.provider_account_ref))


def test_webhook_payin_posts_once_even_when_replayed(client, db, approved, account, payment_provider):
    payment_provider.charges["285959875"] = charge(_ref(db))
    for _ in range(3):
        assert charge_webhook(client, amount=999).status_code == 200
    assert count(db, IncomingPayment) == 1 and count(db, JournalEntry) == 1
    assert payment_provider.verify_calls == 1

    balance = client.get("/salary-account", headers=approved).json()["balance"]
    assert balance == {"amount": 60_000_000, "currency": "NGN", "formatted": "₦600,000.00"}
    [payment] = client.get("/salary-account/payments", headers=approved).json()
    # Amount comes from the verify call, not the webhook body (999).
    assert payment["amount"]["amount"] == 60_000_000 and payment["payer_name"] == "ACME LTD"
    assert payment["source"] == "webhook" and payment["provider_transaction_id"] == "285959875"


def test_webhook_retries_after_provider_outage(client, db, account, payment_provider):
    payment_provider.verify_error = PaymentError("timeout", retryable=True)
    assert charge_webhook(client).status_code == 503
    assert count(db, IncomingPayment) == 0

    payment_provider.verify_error = None
    payment_provider.charges["285959875"] = charge(_ref(db))
    assert charge_webhook(client).status_code == 200
    assert count(db, IncomingPayment) == 1


def test_pending_charge_is_not_credited(client, db, account, payment_provider):
    payment_provider.charges["285959875"] = charge(_ref(db), status="pending")
    assert charge_webhook(client).status_code == 503
    payment_provider.charges["285959875"] = charge(_ref(db), status="failed")
    assert charge_webhook(client).status_code == 200
    assert count(db, IncomingPayment) == 0 and count(db, JournalEntry) == 0


def test_unmatched_and_wrong_currency_payins_are_not_credited(client, db, account, payment_provider):
    payment_provider.charges["1"] = charge("psva_unknown", tx_id="1")
    payment_provider.charges["1"] = VerifiedCharge(**{**payment_provider.charges["1"].__dict__,
                                                      "customer_email": "stranger@x.co"})
    payment_provider.charges["2"] = charge(_ref(db), tx_id="2", currency="USD")
    assert charge_webhook(client, tx_id="1").status_code == 200
    assert charge_webhook(client, tx_id="2").status_code == 200
    assert count(db, IncomingPayment) == 0
    db.expire_all()
    errors = set(db.scalars(select(WebhookEvent.error).where(WebhookEvent.provider == "flutterwave")))
    assert errors == {"no matching active salary account"}


def test_payin_matched_by_customer_email(client, db, account, payment_provider):
    payment_provider.charges["7"] = charge("some-other-ref", tx_id="7")
    assert charge_webhook(client, tx_id="7").status_code == 200
    assert count(db, IncomingPayment) == 1


def test_transfer_events_are_stored_not_credited(client, db):
    from tests.integration.test_webhooks import FIXTURES
    body = (FIXTURES / "flutterwave" / "transfer_successful.json").read_bytes()
    for _ in range(2):
        assert client.post("/webhooks/flutterwave", content=body, headers=HASH).status_code == 200
    assert count(db, WebhookEvent) == 1 and count(db, IncomingPayment) == 0


# ---- admin simulation -------------------------------------------------------------------------

def test_admin_simulated_payin_and_replay(client, db, approved, account, admin):
    body = {"email": "ada@paysplit.dev", "amount": 60_000_000, "transaction_id": "demo-1", "payer_name": "ACME"}
    first = client.post("/admin/payins/simulate", json=body, headers=admin)
    assert first.status_code == 200, first.text
    assert first.json()["outcome"] == "recorded"
    assert first.json()["salary_balance"]["formatted"] == "₦600,000.00"
    replay = client.post("/admin/payins/simulate", json=body, headers=admin).json()
    assert replay["outcome"] == "duplicate" and replay["salary_balance"]["amount"] == 60_000_000
    assert count(db, JournalEntry) == 1

    integrity = client.get("/admin/ledger/integrity", headers=admin).json()
    assert integrity["ok"] and integrity["totals_by_currency"] == {"NGN": 0}


def test_simulation_guards(client, approved, admin, monkeypatch):
    r = client.post("/admin/payins/simulate", json={"email": "ada@paysplit.dev", "amount": 100}, headers=admin)
    assert r.status_code == 409 and error_code(r) == "SALARY_ACCOUNT_REQUIRED"
    assert client.post("/admin/payins/simulate", json={"email": "ada@paysplit.dev", "amount": 100},
                       headers=approved).status_code == 401
    from app.core.config import settings
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "flw_secret_key", "FLWSECK-live")
    r = client.post("/admin/payins/simulate", json={"email": "ada@paysplit.dev", "amount": 100}, headers=admin)
    assert r.status_code == 403 and error_code(r) == "SIMULATION_DISABLED"
