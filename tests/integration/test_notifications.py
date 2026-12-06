from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.db.models import EmailStatus, Notification
from app.domain.money import Money
from app.services import notification_service
from tests.integration.test_auth import error_code
from tests.integration.test_jobs import emails, job_secret, run  # noqa: F401
from tests.integration.test_salary_account import account, admin, approved, count, headers  # noqa: F401
from tests.integration.test_splits import NAIRA, brief, pay  # noqa: F401

LAGOS = ZoneInfo("Africa/Lagos")


def mine(client, h, **params):
    r = client.get("/notifications", params=params, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def types(client, h):
    return sorted(n["type"] for n in mine(client, h, page_size=100)["items"])


def test_payin_and_split_notifications_go_through_the_outbox(client, db, approved, admin, brief,
                                                            payment_provider, outbox):  # noqa: F811
    pay(client, admin, 600_000 * NAIRA, tx="tx-notify")
    got = types(client, approved)
    assert {"salary_received", "split_executed"} <= set(got) and "new_login" in got
    pending = db.scalars(select(Notification).where(Notification.email_status == EmailStatus.PENDING)).all()
    assert {n.type for n in pending} == {"salary_received", "split_executed"}
    before = len(outbox.sent)
    outcome = run(db, payment_provider, outbox, "send_notifications")
    assert outcome.counts["sent"] == 2 and len(outbox.sent) == before + 2
    [salary] = emails(outbox, "Salary received")
    assert "₦600,000.00" in salary.subject
    [split] = emails(outbox, "salary split")
    assert "Pastor: ₦50,000.00 to Pastor Bright" in split.text and "0690000032" not in split.text
    assert run(db, payment_provider, outbox, "send_notifications", trigger="admin").counts["sent"] == 0

    # Replaying the same pay-in doesn't notify twice.
    pay(client, admin, 600_000 * NAIRA, tx="tx-notify")
    assert types(client, approved).count("salary_received") == 1


def test_transfer_receipt_and_failure_are_masked(client, db, approved, admin, brief, payment_provider,
                                                 outbox):  # noqa: F811
    pay(client, admin, 600_000 * NAIRA, tx="tx-rcpt-n")
    transfer = client.get("/transfers", headers=approved).json()["items"][0]
    client.post(f"/admin/transfers/{transfer['id']}/simulate", json={"outcome": "success"}, headers=admin)
    client.post(f"/admin/transfers/{transfer['id']}/simulate", json={"outcome": "reversed"}, headers=admin)
    got = types(client, approved)
    assert got.count("transfer_receipt") == 1 and got.count("transfer_failed") == 1
    run(db, payment_provider, outbox, "send_notifications")
    [receipt] = emails(outbox, "Sent ₦50,000.00 to Pastor Bright")
    [reversed_] = emails(outbox, "was reversed")
    for message in (receipt, reversed_):
        assert "****0032" in message.text and "0690000032" not in message.text


def test_insufficient_funds_notification(client, db, approved, admin, brief):  # noqa: F811
    pay(client, admin, 300_000 * NAIRA, tx="tx-short")
    [n] = [n for n in mine(client, approved, page_size=100)["items"] if n["type"] == "insufficient_funds"]
    assert "Japa" in n["body"] and n["payload"]["rules"]


def test_read_and_list(client, approved, admin, brief):  # noqa: F811
    pay(client, admin, 600_000 * NAIRA, tx="tx-read")
    page = mine(client, approved)
    assert page["unread_count"] == page["total"] >= 3
    first = page["items"][0]["id"]
    r = client.post(f"/notifications/{first}/read", headers=approved)
    assert r.status_code == 200 and r.json()["read"] is True
    assert mine(client, approved)["unread_count"] == page["total"] - 1
    assert first not in [n["id"] for n in mine(client, approved, unread=True)["items"]]
    assert client.post("/notifications/read-all", headers=approved).json()["marked_read"] == page["total"] - 1
    assert mine(client, approved)["unread_count"] == 0


def test_notifications_are_private(client, outbox, approved, admin, brief):  # noqa: F811
    from tests.integration.test_auth import verified_tokens
    pay(client, admin, 600_000 * NAIRA, tx="tx-private")
    nid = mine(client, approved)["items"][0]["id"]
    other = {"Authorization": f"Bearer {verified_tokens(client, outbox, 'eve@paysplit.dev')['access_token']}"}
    assert all(n["type"] == "new_login" for n in mine(client, other)["items"])
    r = client.post(f"/notifications/{nid}/read", headers=other)
    assert r.status_code == 404 and error_code(r) == "NOTIFICATION_NOT_FOUND"


def test_preferences(client, db, approved, admin, brief, payment_provider, outbox):  # noqa: F811
    prefs = {p["type"]: p for p in client.get("/me/notification-preferences", headers=approved).json()["preferences"]}
    assert prefs["new_login"]["mandatory"] and prefs["salary_received"]["email"]
    r = client.put("/me/notification-preferences", json={"email": {"new_login": False}}, headers=approved)
    assert r.status_code == 422 and error_code(r) == "NOTIFICATION_MANDATORY"
    r = client.put("/me/notification-preferences", json={"email": {"nope": False}}, headers=approved)
    assert error_code(r) == "UNKNOWN_NOTIFICATION_TYPE"
    r = client.put("/me/notification-preferences", json={"email": {"salary_received": False}}, headers=approved)
    assert {p["type"]: p["email"] for p in r.json()["preferences"]}["salary_received"] is False

    pay(client, admin, 600_000 * NAIRA, tx="tx-optout")
    run(db, payment_provider, outbox, "send_notifications")
    assert emails(outbox, "Salary received") == []  # still listed in-app
    assert "salary_received" in types(client, approved)

    this_month = datetime.now(LAGOS).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    client.put("/me/notification-preferences", json={"email": {"monthly_summary": False}}, headers=approved)
    next_month = (this_month + timedelta(days=32)).replace(day=1, hour=9)
    assert run(db, payment_provider, outbox, "monthly_summary", now=next_month.astimezone(UTC)).counts == {
        "opted_out": 1}


def test_failed_emails_retry_then_give_up(client, db, approved, admin, brief):  # noqa: F811
    pay(client, admin, 600_000 * NAIRA, tx="tx-flaky")

    class Down:
        def send(self, message):
            raise ConnectionError("smtp down")

    now = datetime.now(UTC)
    assert notification_service.deliver(db, Down(), now=now)["retrying"] == 2
    assert notification_service.deliver(db, Down(), now=now)["retrying"] == 0  # waiting for backoff
    for i in range(1, notification_service.MAX_EMAIL_ATTEMPTS):
        notification_service.deliver(db, Down(), now=now + timedelta(days=i))
    states = {n.email_status for n in db.scalars(select(Notification).where(Notification.email_attempts > 0))}
    assert states == {EmailStatus.FAILED}


def test_dedupe_key_is_unique(db, approved):  # noqa: F811
    from app.db.models import User
    user = db.scalars(select(User).where(User.email == "ada@paysplit.dev")).one()
    message = notification_service.salary_received(user, Money(1, "NGN"), None)
    assert notification_service.record(db, user, "salary_received", "k1", message) is not None
    assert notification_service.record(db, user, "salary_received", "k1", message) is None
    db.commit()
    assert db.scalar(select(Notification).where(Notification.dedupe_key == "k1")) is not None
