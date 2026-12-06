from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.db.base import utcnow
from app.db.models import JobRun, SplitExecution, Transfer
from app.jobs import tasks
from app.providers.payments import PaymentRouter
from app.services import job_service, split_service
from tests.integration.test_auth import error_code
from tests.integration.test_salary_account import account, admin, approved, count, headers  # noqa: F401
from tests.integration.test_splits import NAIRA, brief, pay  # noqa: F401

SECRET = {"X-Job-Secret": "cron-secret-123"}
LAGOS = ZoneInfo("Africa/Lagos")


@pytest.fixture(autouse=True)
def job_secret(monkeypatch):
    monkeypatch.setattr(settings, "job_secret", SECRET["X-Job-Secret"])


def run(db, payment_provider, outbox, name, now=None, trigger="cron"):
    return tasks.run(db, name, PaymentRouter({"NG": payment_provider}), outbox, trigger=trigger, now=now)


def emails(outbox, subject):
    return [m for m in outbox.to("ada@paysplit.dev") if subject in m.subject]


def test_internal_jobs_need_the_secret(client, monkeypatch):
    assert client.post("/internal/jobs/reconcile").status_code == 401
    r = client.post("/internal/jobs/reconcile", headers={"X-Job-Secret": "wrong"})
    assert r.status_code == 401 and error_code(r) == "INVALID_JOB_SECRET"
    r = client.post("/internal/jobs/nope", headers=SECRET)
    assert r.status_code == 404 and error_code(r) == "JOB_NOT_FOUND"
    monkeypatch.setattr(settings, "job_secret", "")
    r = client.post("/internal/jobs/reconcile", headers=SECRET)
    assert r.status_code == 503 and error_code(r) == "JOBS_DISABLED"


def test_each_period_runs_once(client, db):
    first = client.post("/internal/jobs/upcoming_split_reminders", headers=SECRET).json()
    assert first["status"] == "succeeded"
    second = client.post("/internal/jobs/upcoming_split_reminders", headers=SECRET).json()
    assert second == {**first, "status": "already_ran", "counts": {}}
    assert count(db, JobRun) == 1


def test_period_buckets():
    at = datetime(2026, 12, 6, 14, 7, 30, tzinfo=UTC)
    assert job_service.period_for(at, timedelta(minutes=1)) == "2026-12-06T14:07Z"
    assert job_service.period_for(at, timedelta(minutes=5)) == "2026-12-06T14:05Z"
    assert job_service.period_for(at, timedelta(minutes=15)) == "2026-12-06T14:00Z"
    assert job_service.period_for(at, timedelta(hours=1)) == "2026-12-06T14:00Z"


def test_failed_run_is_retried_in_the_same_period(client, db, monkeypatch):
    def boom(db, ctx):
        raise RuntimeError("provider down")

    original = tasks.JOBS["reconcile"]
    monkeypatch.setitem(tasks.JOBS, "reconcile", tasks.Job("reconcile", original.interval, boom))
    r = client.post("/internal/jobs/reconcile", headers=SECRET)
    assert r.status_code == 500 and r.json()["status"] == "failed" and "provider down" in r.json()["error"]
    monkeypatch.setitem(tasks.JOBS, "reconcile", original)
    assert client.post("/internal/jobs/reconcile", headers=SECRET).json()["status"] == "succeeded"
    db.expire_all()
    job_run = db.scalars(select(JobRun)).one()
    assert (job_run.status, job_run.attempts, job_run.error) == ("succeeded", 2, None)


def test_stuck_run_is_taken_over_after_ten_minutes(db):
    now = utcnow()
    db.add(JobRun(job="reconcile", period="p1", subject="", status="running", started_at=now - timedelta(minutes=1)))
    db.add(JobRun(job="reconcile", period="p2", subject="", status="running", started_at=now - timedelta(minutes=11)))
    db.commit()
    assert job_service.claim(db, "reconcile", "p1", now=now) == (None, "running")
    claimed, state = job_service.claim(db, "reconcile", "p2", now=now)
    assert state == "claimed" and claimed.attempts == 2


def test_missed_split_is_run_and_its_transfer_sent(client, db, approved, admin, brief, payment_provider,  # noqa: F811
                                                   outbox, monkeypatch):
    def crash(db, payment):
        raise RuntimeError("worker killed")

    monkeypatch.setattr(split_service, "run_for_payment", crash)
    out = pay(client, admin, 600_000 * NAIRA, tx="tx-crash")
    assert out["outcome"] == "recorded" and out["split_execution_id"] is None
    monkeypatch.undo()
    monkeypatch.setattr(settings, "job_secret", SECRET["X-Job-Secret"])

    # Too fresh: the request that recorded it may still be splitting.
    assert run(db, payment_provider, outbox, "process_pending_splits", trigger="admin").counts == {}
    later = utcnow() + timedelta(minutes=3)
    outcome = run(db, payment_provider, outbox, "process_pending_splits", now=later)
    assert outcome.counts == {"split_pending": 1, "transfers_processing": 1}
    assert count(db, SplitExecution) == 1
    assert db.scalars(select(Transfer)).one().status == "processing"
    assert client.get("/salary-account", headers=approved).json()["balance"]["amount"] == 190_000 * NAIRA
    # Next period: nothing left to split.
    again = run(db, payment_provider, outbox, "process_pending_splits", now=later + timedelta(minutes=5))
    assert again.status == "succeeded" and again.counts == {}


def test_upcoming_split_reminder_goes_out_once(client, db, approved, brief, payment_provider, outbox):  # noqa: F811
    tomorrow = datetime.now(LAGOS).date() + timedelta(days=1)
    assert client.put("/me/salary-date", json={"day": tomorrow.day}, headers=approved).status_code == 200
    assert run(db, payment_provider, outbox, "upcoming_split_reminders").counts == {"sent": 1}
    [message] = emails(outbox, "split runs tomorrow")
    assert "Save 10%: 10.00% of your salary to Savings" in message.text
    assert "Pastor: ₦50,000.00 to Pastor Bright" in message.text
    assert "0690000032" not in message.text
    again = run(db, payment_provider, outbox, "upcoming_split_reminders", trigger="admin")
    assert again.counts == {"already_sent": 1} and len(emails(outbox, "split runs tomorrow")) == 1


def test_no_reminder_on_other_days(client, db, approved, brief, payment_provider, outbox):  # noqa: F811
    other = datetime.now(LAGOS).date() + timedelta(days=3)
    client.put("/me/salary-date", json={"day": other.day}, headers=approved)
    assert run(db, payment_provider, outbox, "upcoming_split_reminders").counts == {}
    assert emails(outbox, "split runs tomorrow") == []


def test_monthly_summary(client, db, approved, admin, brief, payment_provider, outbox):  # noqa: F811
    pay(client, admin, 600_000 * NAIRA, tx="tx-month")
    this_month = datetime.now(LAGOS).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    next_month = (this_month + timedelta(days=32)).replace(day=1, hour=9)
    outcome = run(db, payment_provider, outbox, "monthly_summary", now=next_month.astimezone(UTC))
    assert outcome.counts == {"sent": 1}
    [message] = emails(outbox, f"summary for {this_month:%B %Y}")
    assert "Salary received: ₦600,000.00 (1 payment(s))" in message.text
    assert "Moved to wallets: ₦360,000.00" in message.text
    assert "Sent to beneficiaries: ₦0.00" in message.text
    assert "Salary balance: ₦190,000.00" in message.text and "Savings: ₦60,000.00" in message.text
    again = run(db, payment_provider, outbox, "monthly_summary", now=next_month.astimezone(UTC), trigger="admin")
    assert again.counts == {"already_sent": 1}
    # Still the current month in the user's timezone: no summary yet.
    assert run(db, payment_provider, outbox, "monthly_summary", now=utcnow(), trigger="admin").counts == {}


def test_admin_can_run_and_list_jobs(client, admin):  # noqa: F811
    r = client.post("/admin/jobs/reconcile/run", headers=admin)
    assert r.status_code == 200 and r.json()["status"] == "succeeded" and r.json()["period"].startswith("admin:")
    client.post("/internal/jobs/dispatch_transfers", headers=SECRET)
    runs = client.get("/admin/jobs", headers=admin).json()
    assert runs["total"] == 2 and {i["trigger"] for i in runs["items"]} == {"admin", "cron"}
    assert client.get("/admin/jobs?job=reconcile", headers=admin).json()["total"] == 1
    assert client.post("/admin/jobs/nope/run", headers=admin).status_code == 404
