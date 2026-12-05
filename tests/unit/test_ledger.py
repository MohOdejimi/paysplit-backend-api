import uuid

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from app.domain.ledger import LedgerError, Line, reversal_of, transfer, validate_lines
from app.domain.money import Money

ACCOUNTS = [uuid.UUID(int=i) for i in range(1, 6)]
amounts = st.integers(min_value=1, max_value=10**13)
currencies = st.sampled_from(["NGN", "USD", "GBP"])


@st.composite
def balanced_lines(draw) -> list[Line]:
    """Any entry built from transfers between accounts, in one or more currencies."""
    lines: list[Line] = []
    for _ in range(draw(st.integers(1, 4))):
        source, destination = draw(st.lists(st.sampled_from(ACCOUNTS), min_size=2, max_size=2, unique=True))
        lines += transfer(source, destination, Money(draw(amounts), draw(currencies)))
    return lines


@given(balanced_lines())
def test_entries_built_from_transfers_always_balance(lines):
    assert validate_lines(lines) == lines
    for currency in {ln.money.currency for ln in lines}:
        assert sum(ln.money.amount for ln in lines if ln.money.currency == currency) == 0


@given(balanced_lines(), st.integers(min_value=1, max_value=10**6))
def test_any_unbalanced_change_is_rejected(lines, nudge):
    first = lines[0]
    assume(first.money.amount + nudge != 0)
    lines[0] = Line(first.account_id, Money(first.money.amount + nudge, first.money.currency))
    with pytest.raises(LedgerError, match="does not balance"):
        validate_lines(lines)


@given(balanced_lines())
def test_entry_plus_its_reversal_nets_to_zero_per_account(lines):
    net: dict[tuple, int] = {}
    for ln in lines + reversal_of(lines):
        key = (ln.account_id, ln.money.currency)
        net[key] = net.get(key, 0) + ln.money.amount
    assert set(net.values()) == {0}


def test_balancing_is_per_currency():
    a, b = ACCOUNTS[:2]
    with pytest.raises(LedgerError, match="does not balance"):
        validate_lines([Line(a, Money(-100, "NGN")), Line(b, Money(100, "USD"))])


def test_entry_shape_rules():
    a, b = ACCOUNTS[:2]
    with pytest.raises(LedgerError, match="at least two"):
        validate_lines([Line(a, Money(0, "NGN"))])
    with pytest.raises(LedgerError, match="cannot be zero"):
        validate_lines([Line(a, Money(0, "NGN")), Line(b, Money(0, "NGN"))])
    with pytest.raises(LedgerError, match="positive"):
        transfer(a, b, Money(-1, "NGN"))
    with pytest.raises(LedgerError, match="differ"):
        transfer(a, a, Money(1, "NGN"))
