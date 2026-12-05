"""Database triggers that only exist on Postgres. Run with TEST_POSTGRES_URL set, e.g.
TEST_POSTGRES_URL=postgresql+psycopg://postgres:pg@localhost:5432/paysplit_test"""

import os
import threading
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.core.errors import AppError
from app.db.base import Base
from app.db.models import AccountType, JournalEntry, Posting
from app.domain.money import Money
from app.services import ledger_service as ledger
from tests.integration.test_ledger import make_user

URL = os.environ.get("TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_POSTGRES_URL not set")


@pytest.fixture
def pg():
    engine = create_engine(URL)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_commit_rejects_unbalanced_or_single_sided_entries(pg):
    db = pg()
    user = make_user(db)
    salary = ledger.salary_account(db, user.id, "NGN")
    external = ledger.system_account(db, AccountType.EXTERNAL_WORLD, "NGN")
    db.commit()
    for amounts in ([500], [-500, 400]):
        entry = JournalEntry(reference=f"raw-{len(amounts)}", type="reversal")
        db.add(entry)
        db.flush()
        for account, amount in zip((salary, external), amounts, strict=False):
            db.add(Posting(entry_id=entry.id, account_id=account.id, amount=amount, currency="NGN"))
        db.flush()
        with pytest.raises(IntegrityError, match="does not balance|at least two postings"):
            db.commit()
        db.rollback()
    entry = JournalEntry(reference="empty", type="reversal")
    db.add(entry)
    with pytest.raises(IntegrityError, match="at least two postings"):
        db.commit()
    db.close()


def test_append_only_and_currency_must_match_account(pg):
    db = pg()
    user = make_user(db)
    ledger.record_salary_received(db, user.id, Money(100, "NGN"), "p1")
    db.commit()
    for sql in ("UPDATE postings SET amount = 1", "DELETE FROM journal_entries"):
        with pytest.raises(IntegrityError, match="append-only"):
            db.execute(text(sql))
        db.rollback()
    salary = ledger.salary_account(db, user.id, "NGN")
    entry = JournalEntry(reference="fx", type="reversal")
    db.add(entry)
    db.flush()
    db.add(Posting(entry_id=entry.id, account_id=salary.id, amount=1, currency="USD"))
    with pytest.raises(IntegrityError, match="fk_postings_account_currency"):
        db.flush()
    db.close()


def test_concurrent_spends_cannot_overdraw(pg):
    db = pg()
    user = make_user(db)
    ledger.record_salary_received(db, user.id, Money(600_000_00, "NGN"), "p1")
    db.commit()
    db.close()
    barrier, outcomes = threading.Barrier(4), []

    def spend(i: int) -> None:
        session = pg()
        try:
            barrier.wait()
            ledger.allocate_to_wallet(session, user.id, uuid.uuid4(), Money(250_000_00, "NGN"), f"a{i}")
            session.commit()
            outcomes.append("ok")
        except AppError as exc:
            session.rollback()
            outcomes.append(exc.code)
        finally:
            session.close()

    threads = [threading.Thread(target=spend, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(outcomes) == ["INSUFFICIENT_FUNDS", "INSUFFICIENT_FUNDS", "ok", "ok"]
    db = pg()
    assert ledger.balance(db, ledger.salary_account(db, user.id, "NGN")) == Money(100_000_00, "NGN")
    assert ledger.verify(db).ok
    db.close()
