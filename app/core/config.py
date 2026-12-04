from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "PaySplit API"
    environment: str = "development"

    database_url: str = ""
    sentry_dsn: str = ""

    flw_secret_key: str = ""
    flw_public_key: str = ""
    flw_webhook_hash: str = ""

    smile_id_partner_id: str = ""
    smile_id_api_key: str = ""
    smile_id_callback_url: str = ""

    brevo_api_key: str = ""
    email_from: str = ""
    email_from_name: str = "PaySplit"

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
