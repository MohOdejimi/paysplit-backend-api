from app.core.config import settings
from app.core.errors import AppError
from app.providers.ports import VerificationProvider


class VerificationRouter:
    """Picks the KYC provider for a user's country."""

    def __init__(self, by_country: dict[str, VerificationProvider]) -> None:
        self._by_country = by_country

    def for_country(self, country: str | None) -> VerificationProvider:
        provider = self._by_country.get(country or "")
        if provider is None:
            raise AppError(422, "COUNTRY_UNSUPPORTED", "Identity verification is not available for this country.")
        return provider

    def by_name(self, name: str) -> VerificationProvider | None:
        return next((p for p in self._by_country.values() if p.name == name), None)


def build_verification_router() -> VerificationRouter:
    from app.providers.smileid import SmileIdVerificationProvider

    smile = SmileIdVerificationProvider(
        partner_id=settings.smile_id_partner_id,
        api_key=settings.smile_id_api_key,
        environment=settings.smile_id_environment,
        callback_url=settings.smile_id_callback_url,
        privacy_policy_url=settings.privacy_policy_url,
    )
    return VerificationRouter({"NG": smile})
