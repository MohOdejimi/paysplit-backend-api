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

    smile_id_partner_id: str = ""
    smile_id_api_key: str = ""
    smile_id_callback_url: str = ""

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
        return self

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
