from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_JWT_SECRET = "dev-only-insecure-jwt-secret-change-me"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "PaySplit API"
    environment: str = "development"

    database_url: str = ""
    sentry_dsn: str = ""
    # Comma-separated browser origins allowed to call the API, e.g. "https://app.paysplit.dev".
    cors_origins: str = ""
    max_request_bytes: int = 8 * 1024 * 1024  # KYC liveness sends up to three 2 MB JPEGs
    log_level: str = "INFO"
    json_logs: bool = True

    jwt_secret: str = ""
    access_token_ttl_minutes: int = 15
    refresh_token_ttl_days: int = 30
    email_code_ttl_minutes: int = 15
    email_code_max_attempts: int = 5
    login_max_failures: int = 5
    login_lockout_minutes: int = 15

    flw_secret_key: str = ""
    flw_public_key: str = ""
    flw_webhook_hash: str = ""
    flw_base_url: str = "https://api.flutterwave.com/v3"
    # Test mode only: which sandbox outcome new transfer references ask for (success | failed).
    flw_test_transfer_outcome: str = "success"

    # Shared secret for POST /internal/jobs/{name}; the endpoint is off while empty.
    job_secret: str = ""

    smile_id_partner_id: str = ""
    smile_id_api_key: str = ""
    smile_id_callback_url: str = ""
    smile_id_environment: str = "sandbox"
    smile_id_webhook_tolerance_seconds: int = 600

    # Key material for encrypting/hashing ID numbers; falls back to JWT_SECRET when unset.
    pii_secret: str = ""
    privacy_policy_url: str = "https://github.com/MohOdejimi/paysplit-backend-api/blob/main/docs/privacy-policy.md"
    kyc_max_attempts: int = 3
    kyc_poll_interval_seconds: int = 30
    kyc_tier1_per_transfer_limit_kobo: int = 50_000_000
    kyc_tier1_daily_limit_kobo: int = 200_000_000

    mailjet_api_key: str = ""
    mailjet_secret_key: str = ""
    gmail_client_id: str = ""
    gmail_client_secret: str = ""
    gmail_refresh_token: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    email_from: str = ""
    email_from_name: str = "PaySplit"

    @model_validator(mode="after")
    def _require_secrets_in_production(self) -> "Settings":
        if not self.jwt_secret:
            if self.environment == "production":
                raise ValueError("JWT_SECRET must be set in production")
            self.jwt_secret = DEV_JWT_SECRET
        if not self.pii_secret:
            self.pii_secret = self.jwt_secret
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.cors_origins.split(",") if o.strip()]

    @property
    def simulated_payins_allowed(self) -> bool:
        """Fake pay-ins only make sense against a test-mode provider account."""
        return self.environment in {"development", "test"} or self.flw_secret_key.startswith("FLWSECK_TEST")

    @property
    def flw_test_mode(self) -> bool:
        return self.flw_secret_key.startswith("FLWSECK_TEST")

    @property
    def sqlalchemy_url(self) -> str:
        url = self.database_url
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url[len(prefix):]
        return url


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
