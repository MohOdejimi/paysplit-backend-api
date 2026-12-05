import uuid

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import create_engine, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.errors import AppError
from app.core.security import hash_password
from app.db.base import Base, utcnow
from app.db.models import AccountType, EntryType, JournalEntry, LedgerAccount, Posting, User
from app.db.models.ledger import LedgerImmutableError
from app.domain.ledger import LedgerError, Line
from app.domain.money import Money
from app.services import ledger_service as ledger
from tests.integration.test_auth import PW, bearer, make_admin

NGN = "NGN"


def ngn(naira: int) -> Money:
    return Money(naira * 100, NGN)


def make_user(db, email="ada@paysplit.dev") -> User:
    user = User(first_name="Ada", last_name="Lovelace", email=email, password_hash=hash_password(PW),
                email_verified_at=utcnow())
    db.add(user)
    db.commit()
    return user


def balances(db, user) -> dict[str, int]:
    return {a.code.split(":")[0] + (":" + str(a.ref_id) if a.ref_id else ""): ledger.balance(db, a).amount
            for a in ledger.user_accounts(db, user.id)}


def assert_consistent(db):
    report = ledger.verify(db)
    assert report.ok, report


# ---- flows ----------------------------------------------------------------------------------

def test_salary_split_and_transfer_lifecycle(db):
    user, wallet = make_user(db), uuid.uuid4()
    ledger.record_salary_received(db, user.id, ngn(600_000), "payin:flw-1")
    ledger.allocate_to_wallet(db, user.id, wallet, ngn(60_000), "split:1:wallet")
    ledger.reserve_transfer(db, user.id, ngn(100_000), "split:1:rent")
    ledger.reserve_transfer(db, user.id, ngn(50_000), "split:1:mum")
    db.commit()
    salary = ledger.salary_account(db, user.id, NGN)
    payable = ledger.payable_account(db, user.id, NGN)
    assert ledger.balance(db, salary) == ngn(390_000)
    assert ledger.balance(db, payable) == ngn(150_000)

    ledger.settle_transfer(db, user.id, ngn(100_000), "transfer:rent:success")
    ledger.release_transfer(db, user.id, ngn(50_000), "transfer:mum:failed")
    db.commit()
    assert ledger.balance(db, salary) == ngn(440_000)
    assert ledger.balance(db, payable) == ngn(0)
    assert ledger.balance(db, ledger.wallet_account(db, user.id, wallet, NGN)) == ngn(60_000)
    external = ledger.system_account(db, AccountType.EXTERNAL_WORLD, NGN)
    assert ledger.balance(db, external) == ngn(-500_000)
    for account in (salary, payable, external):
        assert ledger.balance(db, account) == ledger.derived_balance(db, account)
    assert_consistent(db)


def test_wallet_to_salary(db):
    user, wallet = make_user(db), uuid.uuid4()
    ledger.record_salary_received(db, user.id, ngn(1_000), "p1")
    ledger.allocate_to_wallet(db, user.id, wallet, ngn(400), "a1")
    ledger.wallet_to_salary(db, user.id, wallet, ngn(150), "m1")
    db.commit()
    assert balances(db, user) == {"salary": 75_000, f"wallet:{wallet}": 25_000}


def test_entry_records_metadata(db):
    user, split_id = make_user(db), uuid.uuid4()
    ledger.record_salary_received(db, user.id, ngn(10), "p1")
    entry = ledger.reserve_transfer(db, user.id, ngn(4), "r1", split_execution_id=split_id)
    db.commit()
    assert entry.type == EntryType.BENEFICIARY_TRANSFER and entry.split_execution_id == split_id
    assert sorted(p.amount for p in entry.postings) == [-400, 400]
    assert {p.currency for p in entry.postings} == {NGN}


# ---- safety ---------------------------------------------------------------------------------

def test_cannot_spend_more_than_the_salary_balance(db):
    user = make_user(db)
    ledger.record_salary_received(db, user.id, ngn(100), "p1")
    db.commit()
    with pytest.raises(AppError) as exc:
        ledger.reserve_transfer(db, user.id, ngn(101), "r1")
    assert exc.value.code == "INSUFFICIENT_FUNDS"
    db.commit()
    # Nothing from the failed entry is left behind.
    assert db.query(JournalEntry).filter_by(reference="r1").count() == 0
    assert balances(db, user) == {"salary": 10_000, "beneficiary_payable": 0}
    assert_consistent(db)


def test_settle_and_release_need_reserved_funds(db):
    user = make_user(db)
    ledger.record_salary_received(db, user.id, ngn(100), "p1")
    ledger.reserve_transfer(db, user.id, ngn(30), "r1")
    db.commit()
    for flow in (ledger.settle_transfer, ledger.release_transfer):
        with pytest.raises(AppError, match="Not enough funds"):
            flow(db, user.id, ngn(31), f"{flow.__name__}:1")
    db.rollback()
    assert_consistent(db)


def test_database_rejects_negative_user_balances(db):
    user = make_user(db)
    salary = ledger.salary_account(db, user.id, NGN)
    external = ledger.system_account(db, AccountType.EXTERNAL_WORLD, NGN)
    db.commit()
    db.execute(update(LedgerAccount).where(LedgerAccount.id == external.id).values(balance=-5))
    db.commit()
    with pytest.raises(IntegrityError):
        db.execute(update(LedgerAccount).where(LedgerAccount.id == salary.id).values(balance=-5))
        db.commit()


def test_same_reference_is_idempotent_and_different_lines_conflict(db):
    user = make_user(db)
    first = ledger.record_salary_received(db, user.id, ngn(500), "payin:flw-9")
    db.commit()
    for _ in range(3):
        assert ledger.record_salary_received(db, user.id, ngn(500), "payin:flw-9").id == first.id
    db.commit()
    assert db.query(JournalEntry).count() == 1
    assert balances(db, user) == {"salary": 50_000}
    with pytest.raises(AppError) as exc:
        ledger.record_salary_received(db, user.id, ngn(501), "payin:flw-9")
    assert exc.value.code == "LEDGER_REFERENCE_CONFLICT"


def test_unbalanced_or_mismatched_entries_are_rejected(db):
    user = make_user(db)
    salary = ledger.salary_account(db, user.id, NGN)
    external = ledger.system_account(db, AccountType.EXTERNAL_WORLD, NGN)
    usd_external = ledger.system_account(db, AccountType.EXTERNAL_WORLD, "USD")
    with pytest.raises(LedgerError, match="does not balance"):
        ledger.post_entry(db, reference="bad", type=EntryType.REVERSAL,
                          lines=[Line(external.id, ngn(-1)), Line(salary.id, ngn(2))])
    with pytest.raises(LedgerError, match="holds NGN, not USD"):
        ledger.post_entry(db, reference="fx", type=EntryType.REVERSAL,
                          lines=[Line(usd_external.id, Money(-100, "USD")), Line(salary.id, Money(100, "USD"))])
    with pytest.raises(LedgerError, match="Unknown ledger account"):
        ledger.post_entry(db, reference="ghost", type=EntryType.REVERSAL,
                          lines=[Line(external.id, ngn(-1)), Line(uuid.uuid4(), ngn(1))])


def test_entries_and_postings_are_append_only(db):
    user = make_user(db)
    entry = ledger.record_salary_received(db, user.id, ngn(100), "p1")
    db.commit()
    entry.description = "edited"
    with pytest.raises(LedgerImmutableError):
        db.flush()
    db.rollback()
    db.delete(entry.postings[0])
    with pytest.raises(LedgerImmutableError):
        db.flush()
    db.rollback()
    # Raw SQL bypasses the ORM guard but not the database triggers.
    for sql in ("UPDATE postings SET amount = 1", "DELETE FROM postings", "UPDATE journal_entries SET type = 'x'",
                "DELETE FROM journal_entries"):
        with pytest.raises(IntegrityError, match="append-only"):
            db.execute(text(sql))
        db.rollback()
    assert_consistent(db)


def test_reversal_is_a_new_compensating_entry_and_happens_once(db):
    user, wallet = make_user(db), uuid.uuid4()
    ledger.record_salary_received(db, user.id, ngn(1_000), "p1")
    allocation = ledger.allocate_to_wallet(db, user.id, wallet, ngn(300), "a1")
    db.commit()
    reversal = ledger.reverse_entry(db, allocation, "a1:reversal")
    db.commit()
    assert reversal.reverses_entry_id == allocation.id and reversal.type == EntryType.REVERSAL
    assert sorted(p.amount for p in reversal.postings) == [-30_000, 30_000]
    assert balances(db, user) == {"salary": 100_000, f"wallet:{wallet}": 0}
    assert ledger.reverse_entry(db, allocation, "a1:reversal").id == reversal.id
    with pytest.raises(AppError) as exc:
        ledger.reverse_entry(db, allocation, "a1:reversal-2")
    assert exc.value.code == "LEDGER_ALREADY_REVERSED"
    with pytest.raises(LedgerError):
        ledger.reverse_entry(db, reversal, "a1:reversal:reversal")
    assert db.query(JournalEntry).count() == 3 and db.query(Posting).count() == 6
    assert_consistent(db)


def test_reversing_a_transfer_reservation_is_a_transfer_reversal(db):
    user = make_user(db)
    ledger.record_salary_received(db, user.id, ngn(100), "p1")
    hold = ledger.reserve_transfer(db, user.id, ngn(40), "r1")
    assert ledger.reverse_entry(db, hold, "r1:reversal").type == EntryType.TRANSFER_REVERSAL


def test_reversal_cannot_overdraw(db):
    user, wallet = make_user(db), uuid.uuid4()
    salary_in = ledger.record_salary_received(db, user.id, ngn(100), "p1")
    ledger.allocate_to_wallet(db, user.id, wallet, ngn(100), "a1")
    db.commit()
    with pytest.raises(AppError, match="Not enough funds"):
        ledger.reverse_entry(db, salary_in, "p1:reversal")


def test_currencies_are_kept_apart(db):
    user = make_user(db)
    ledger.record_salary_received(db, user.id, ngn(1_000), "p-ngn")
    ledger.record_salary_received(db, user.id, Money(250_00, "USD"), "p-usd")
    db.commit()
    with pytest.raises(AppError, match="Not enough funds"):
        ledger.reserve_transfer(db, user.id, Money(300_00, "USD"), "r-usd")
    db.rollback()
    by_currency = {a.currency: ledger.balance(db, a) for a in ledger.user_accounts(db, user.id)}
    assert by_currency == {"NGN": ngn(1_000), "USD": Money(250_00, "USD")}
    assert ledger.verify(db).totals_by_currency == {"NGN": 0, "USD": 0}


def test_account_rules(db):
    user = make_user(db)
    assert ledger.salary_account(db, user.id, "ngn").id == ledger.salary_account(db, user.id, NGN).id
    with pytest.raises(LedgerError):
        ledger.get_or_create_account(db, AccountType.SALARY, NGN)
    with pytest.raises(LedgerError):
        ledger.get_or_create_account(db, AccountType.EXTERNAL_WORLD, NGN, owner_user_id=user.id)
    with pytest.raises(LedgerError):
        ledger.get_or_create_account(db, AccountType.WALLET, NGN, owner_user_id=user.id)


def test_verify_detects_a_drifted_cached_balance(db):
    user = make_user(db)
    ledger.record_salary_received(db, user.id, ngn(100), "p1")
    db.commit()
    salary = ledger.salary_account(db, user.id, NGN)
    db.execute(update(LedgerAccount).where(LedgerAccount.id == salary.id).values(balance=1))
    report = ledger.verify(db)
    assert not report.ok
    assert report.balance_mismatches == [{"account": salary.code, "currency": NGN, "cached": 1, "derived": 10_000}]


# ---- property: random sequences of money movements -----------------------------------------

OPS = st.lists(
    st.tuples(st.sampled_from(["salary", "allocate", "to_salary", "reserve", "settle", "release", "reverse"]),
              st.integers(min_value=1, max_value=500_000_00), st.integers(min_value=0, max_value=1)),
    min_size=1, max_size=25,
)


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(OPS)
def test_balances_always_equal_the_sum_of_postings(ops):
    engine = create_engine("sqlite+pysqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    try:
        user = make_user(db)
        wallets = [uuid.uuid4(), uuid.uuid4()]
        model = {"salary": 0, "payable": 0, wallets[0]: 0, wallets[1]: 0}
        entries: list[tuple[JournalEntry, dict]] = []
        for i, (op, amount, pick) in enumerate(ops):
            money, wallet, ref = Money(amount, NGN), wallets[pick], f"op-{i}"
            moves = {
                "salary": (None, "salary", lambda: ledger.record_salary_received(db, user.id, money, ref)),
                "allocate": ("salary", wallet, lambda: ledger.allocate_to_wallet(db, user.id, wallet, money, ref)),
                "to_salary": (wallet, "salary", lambda: ledger.wallet_to_salary(db, user.id, wallet, money, ref)),
                "reserve": ("salary", "payable", lambda: ledger.reserve_transfer(db, user.id, money, ref)),
                "settle": ("payable", None, lambda: ledger.settle_transfer(db, user.id, money, ref)),
                "release": ("payable", "salary", lambda: ledger.release_transfer(db, user.id, money, ref)),
            }
            if op == "reverse":
                candidates = [(e, d) for e, d in entries if not d.get("reversed")]
                if not candidates:
                    continue
                entry, delta = candidates[pick % len(candidates)]
                undo = {k: -v for k, v in delta.items()}
                ok = all(model[k] + v >= 0 for k, v in undo.items())
                try:
                    ledger.reverse_entry(db, entry, ref)
                    assert ok
                    delta["reversed"] = True
                    for k, v in undo.items():
                        model[k] += v
                except AppError as exc:
                    assert not ok and exc.code == "INSUFFICIENT_FUNDS"
            else:
                source, target, call = moves[op]
                ok = source is None or model[source] >= amount
                try:
                    entry = call()
                    assert ok
                    delta = {k: v for k, v in ((source, -amount), (target, amount)) if k is not None}
                    for k, v in delta.items():
                        model[k] += v
                    entries.append((entry, delta))
                except AppError as exc:
                    assert not ok and exc.code == "INSUFFICIENT_FUNDS"
            db.commit()

            actual = {"salary": 0, "payable": 0, wallets[0]: 0, wallets[1]: 0}
            for account in ledger.user_accounts(db, user.id):
                key = account.ref_id if account.type == AccountType.WALLET else (
                    "salary" if account.type == AccountType.SALARY else "payable")
                actual[key] = ledger.balance(db, account).amount
            assert actual == model
            assert_consistent(db)
    finally:
        db.close()
        engine.dispose()


# ---- admin endpoint ---------------------------------------------------------------------------

def test_admin_ledger_integrity_endpoint(client, db, session_factory):
    make_admin(db)
    user = make_user(db)
    ledger.record_salary_received(db, user.id, ngn(600_000), "p1")
    db.commit()
    url = "/admin/ledger/integrity"
    assert client.get(url).status_code == 401
    token = client.post("/admin/auth/login", json={"email": "admin@paysplit.dev", "password": PW}).json()
    r = client.get(url, headers=bearer(token["access_token"]))
    assert r.status_code == 200
    assert r.json() == {"ok": True, "accounts_checked": 2, "entries_checked": 1, "balance_mismatches": [],
                        "unbalanced_entries": [], "totals_by_currency": {"NGN": 0}}
