from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

# ISO 4217 minor-unit exponents. Add a currency here before it can be held in the ledger.
CURRENCY_EXPONENTS: dict[str, int] = {
    "NGN": 2,
    "GHS": 2,
    "KES": 2,
    "ZAR": 2,
    "USD": 2,
    "GBP": 2,
    "EUR": 2,
    "JPY": 0,
}

CURRENCY_SYMBOLS: dict[str, str] = {"NGN": "₦", "USD": "$", "GBP": "£", "EUR": "€", "JPY": "¥"}


class CurrencyError(ValueError):
    pass


def normalize_currency(code: str) -> str:
    currency = code.strip().upper()
    if currency not in CURRENCY_EXPONENTS:
        raise CurrencyError(f"Unsupported currency: {code!r}")
    return currency


@dataclass(frozen=True, slots=True)
class Money:
    """An integer amount in the currency's minor unit (kobo for NGN, cents for USD)."""

    amount: int
    currency: str

    def __post_init__(self) -> None:
        if isinstance(self.amount, bool) or not isinstance(self.amount, int):
            raise TypeError("Money.amount must be an int in minor units")
        object.__setattr__(self, "currency", normalize_currency(self.currency))

    def _same(self, other: "Money") -> None:
        if not isinstance(other, Money) or other.currency != self.currency:
            raise CurrencyError(f"Cannot combine {self.currency} with {getattr(other, 'currency', other)!r}")

    def __add__(self, other: "Money") -> "Money":
        self._same(other)
        return Money(self.amount + other.amount, self.currency)

    def __sub__(self, other: "Money") -> "Money":
        self._same(other)
        return Money(self.amount - other.amount, self.currency)

    def __neg__(self) -> "Money":
        return Money(-self.amount, self.currency)

    @classmethod
    def zero(cls, currency: str) -> "Money":
        return cls(0, currency)

    def format(self) -> str:
        exponent = CURRENCY_EXPONENTS[self.currency]
        sign = "-" if self.amount < 0 else ""
        major, minor = divmod(abs(self.amount), 10**exponent)
        text = f"{major:,}" + (f".{minor:0{exponent}d}" if exponent else "")
        symbol = CURRENCY_SYMBOLS.get(self.currency)
        return f"{sign}{symbol}{text}" if symbol else f"{sign}{self.currency} {text}"


def to_minor(amount: object, currency: str) -> int:
    """Provider decimal amount (e.g. naira "1500.50") -> integer minor units, exactly."""
    currency = normalize_currency(currency)
    try:
        scaled = Decimal(str(amount)).scaleb(CURRENCY_EXPONENTS[currency])
    except InvalidOperation as exc:
        raise CurrencyError(f"Invalid amount: {amount!r}") from exc
    if scaled != scaled.to_integral_value():
        raise CurrencyError(f"{amount!r} has more precision than {currency} allows")
    return int(scaled)


def to_major(money: Money) -> Decimal:
    return Decimal(money.amount).scaleb(-CURRENCY_EXPONENTS[money.currency])
