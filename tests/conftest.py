import os

# Env vars take precedence over .env, so tests never depend on real secrets.
os.environ.update(
    {
        "SENTRY_DSN": "",
        "FLW_WEBHOOK_HASH": "test-flw-hash",
        "SMILE_ID_PARTNER_ID": "1234",
        "SMILE_ID_API_KEY": "test-smile-key",
    }
)
