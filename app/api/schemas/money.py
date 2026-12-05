from pydantic import BaseModel

from app.domain.money import Money


class MoneyResponse(BaseModel):
    """Amounts are integers in the currency's minor unit (kobo for NGN)."""

    amount: int
    currency: str
    formatted: str

    @classmethod
    def of(cls, money: Money) -> "MoneyResponse":
        return cls(amount=money.amount, currency=money.currency, formatted=money.format())
