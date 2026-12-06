from app.core.config import settings
from app.core.errors import AppError
from app.providers.ports import PaymentProvider


class PaymentRouter:
    """Picks the pay-in/payout provider for a user's country."""

    def __init__(self, by_country: dict[str, PaymentProvider]) -> None:
        self._by_country = by_country

    def for_country(self, country: str | None) -> PaymentProvider:
        provider = self._by_country.get(country or "")
        if provider is None:
            raise AppError(422, "COUNTRY_UNSUPPORTED", "Salary accounts are not available for this country.")
        return provider

    def by_name(self, name: str) -> PaymentProvider | None:
        return next((p for p in self._by_country.values() if p.name == name), None)


def build_payment_router() -> PaymentRouter:
    from app.providers.flutterwave import FlutterwavePaymentProvider

    return PaymentRouter({"NG": FlutterwavePaymentProvider(settings.flw_secret_key, settings.flw_base_url)})
