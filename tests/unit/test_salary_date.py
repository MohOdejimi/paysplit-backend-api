from datetime import date

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.domain.money import CurrencyError, Money, to_major, to_minor
from app.domain.salary import next_salary_date


@pytest.mark.parametrize("day,today,expected", [
    (25, date(2026, 12, 5), date(2026, 12, 25)),
    (25, date(2026, 12, 25), date(2026, 12, 25)),
    (25, date(2026, 12, 26), date(2027, 1, 25)),
    (31, date(2027, 2, 1), date(2027, 2, 28)),
    (31, date(2028, 2, 1), date(2028, 2, 29)),
    (30, date(2027, 1, 31), date(2027, 2, 28)),
    (31, date(2027, 3, 1), date(2027, 3, 31)),
    (1, date(2026, 12, 2), date(2027, 1, 1)),
])
def test_next_salary_date(day, today, expected):
    assert next_salary_date(day, today) == expected


@given(st.integers(1, 31), st.dates(date(2000, 1, 1), date(2100, 12, 1)))
def test_next_salary_date_is_soon_and_never_in_the_past(day, today):
    result = next_salary_date(day, today)
    assert today <= result and (result - today).days <= 31
    assert result.day == day or result.day < day  # only moved back for short months


def test_invalid_salary_day():
    with pytest.raises(ValueError):
        next_salary_date(0, date(2026, 1, 1))


def test_to_minor_is_exact():
    assert to_minor("1500.50", "NGN") == 150050
    assert to_minor(600000, "NGN") == 60000000
    assert to_minor("0.29", "ngn") == 29
    assert to_minor("1200", "JPY") == 1200
    for bad in ("1.005", "abc", None):
        with pytest.raises(CurrencyError):
            to_minor(bad, "NGN")


@given(st.integers(0, 10**12))
def test_to_major_round_trips(amount):
    assert to_minor(to_major(Money(amount, "NGN")), "NGN") == amount
