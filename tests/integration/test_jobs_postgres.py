"""Concurrent cron calls on Postgres: only one claims a period."""
import threading

from sqlalchemy import func, select

from app.db.models import JobRun
from app.services import job_service
from tests.integration.test_ledger_postgres import pg, pytestmark  # noqa: F401


def test_concurrent_claims_run_a_period_once(pg):  # noqa: F811
    n, barrier, states = 4, threading.Barrier(4), []

    def go():
        db = pg()
        barrier.wait()
        try:
            states.append(job_service.claim(db, "reconcile", "2026-12-06T14:00Z")[1])
        finally:
            db.close()

    threads = [threading.Thread(target=go) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(states) == ["claimed"] + ["running"] * (n - 1)
    with pg() as db:
        assert db.scalar(select(func.count()).select_from(JobRun)) == 1
