import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.domain.money import CURRENCY_EXPONENTS, CurrencyError, Money, normalize_currency


def test_amount_must_be_integer_minor_units():
    for bad in (1.5, "100", True, None):
        with pytest.raises(TypeError):
            Money(bad, "NGN")


def test_currency_is_normalised_and_validated():
    assert Money(1, " ngn ").currency == "NGN"
    assert normalize_currency("usd") == "USD"
    with pytest.raises(CurrencyError):
        Money(1, "XYZ")


def test_arithmetic_refuses_to_mix_currencies():
    assert Money(500, "NGN") + Money(250, "NGN") == Money(750, "NGN")
    assert Money(500, "NGN") - Money(750, "NGN") == Money(-250, "NGN")
    assert -Money(5, "USD") == Money(-5, "USD")
    with pytest.raises(CurrencyError):
        Money(1, "NGN") + Money(1, "USD")


@pytest.mark.parametrize(("money", "text"), [
    (Money(600_000_00, "NGN"), "₦600,000.00"),
    (Money(5, "NGN"), "₦0.05"),
    (Money(-123_45, "USD"), "-$123.45"),
    (Money(1500, "JPY"), "¥1,500"),
    (Money(1_000_00, "KES"), "KES 1,000.00"),
])
def test_format(money, text):
    assert money.format() == text


@given(st.integers(min_value=-(10**15), max_value=10**15), st.sampled_from(sorted(CURRENCY_EXPONENTS)))
def test_format_round_trips_to_minor_units(amount, currency):
    text = Money(amount, currency).format()
    digits = "".join(c for c in text if c.isdigit())
    assert int(digits) == abs(amount)
    assert text.startswith("-") == (amount < 0)
