"""Concurrent split runs on Postgres, where the salary-account row lock actually serialises them."""
import threading
import uuid

from sqlalchemy import func, select

from app.core.errors import AppError
from app.db.models import IncomingPayment, SalaryAccount, SplitExecution, SplitRule, User, Wallet
from app.domain.money import Money
from app.services import ledger_service as ledger
from app.services import split_service
from tests.integration.test_ledger import make_user
from tests.integration.test_ledger_postgres import pg, pytestmark  # noqa: F401

AMOUNT = 600_000_00


def _setup(db):
    user = make_user(db)
    wallet = Wallet(user_id=user.id, name="Savings", category="savings", currency="NGN")
    account = SalaryAccount(user_id=user.id, provider="flutterwave", currency="NGN",
                            provider_account_ref=f"psva_{uuid.uuid4().hex[:10]}", status="active")
    db.add_all([wallet, account])
    db.flush()
    db.add(SplitRule(user_id=user.id, name="All of it", destination_type="wallet", destination_id=wallet.id,
                     method="percentage", percentage_bps=10_000, currency="NGN", priority=1, status="active"))
    entry = ledger.record_salary_received(db, user.id, Money(AMOUNT, "NGN"), f"p-{uuid.uuid4()}")
    payment = IncomingPayment(user_id=user.id, salary_account_id=account.id, provider="flutterwave",
                              provider_transaction_id="tx1", amount=AMOUNT, currency="NGN", journal_entry_id=entry.id)
    db.add(payment)
    db.commit()
    return user, wallet, payment


def _race(pg, n, work):  # noqa: F811
    barrier, errors = threading.Barrier(n), []

    def go(i):
        db = pg()
        barrier.wait()
        try:
            work(db, i)
        except AppError as exc:
            errors.append(exc.code)
        finally:
            db.close()

    threads = [threading.Thread(target=go, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return errors


def _check(db, user, wallet):
    assert db.scalar(select(func.count()).select_from(SplitExecution)) == 1
    assert ledger.balance(db, ledger.wallet_account(db, user.id, wallet.id, "NGN")).amount == AMOUNT
    assert ledger.verify(db).ok


def test_concurrent_manual_runs_never_double_allocate(pg):  # noqa: F811
    db = pg()
    user, wallet, _ = _setup(db)
    errors = _race(pg, 4, lambda s, i: split_service.run_now(s, s.get(User, user.id), f"key-{i:04d}"))
    assert errors == ["NO_UNALLOCATED_FUNDS"] * 3
    _check(db, user, wallet)
    db.close()


def test_concurrent_auto_runs_split_a_payment_once(pg):  # noqa: F811
    db = pg()
    user, wallet, payment = _setup(db)
    errors = _race(pg, 4, lambda s, i: split_service.run_for_payment(s, s.get(IncomingPayment, payment.id)))
    assert errors == []
    _check(db, user, wallet)
    db.close()
