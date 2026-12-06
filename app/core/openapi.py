from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

DESCRIPTION = """
PaySplit receives a user's salary into a dedicated Flutterwave virtual account and splits it automatically
into savings wallets and bank beneficiaries according to the user's rules.

* **Money** is always an integer in minor units (kobo for NGN) with an explicit currency. No floats.
* **Auth:** `Authorization: Bearer <access_token>` from `/auth/login` (users) or `/admin/auth/login` (admins).
  Access tokens last 15 minutes; rotate with `/auth/refresh`.
* **Idempotency:** money-moving POSTs (`/splits/run-now`, `/wallets/{id}/move-to-salary`) take a client-generated key.
  Repeating a key returns the original result instead of moving money twice.
* **Errors** always look like `{"error": {"code", "message", "details"}}`. Codes are listed in `docs/error-codes.md`.
* Every response has an `X-Request-ID` header; quote it when reporting a problem.
"""

TAGS = [
    {"name": "auth", "description": "Registration, email verification, login, sessions and password recovery."},
    {"name": "me", "description": "Profile, onboarding progress, salary date and data export."},
    {"name": "kyc", "description": "Identity (BVN/NIN) and liveness through Smile ID. Required before any money action."},
    {"name": "salary account", "description": "The user's Flutterwave virtual account and its incoming payments."},
    {"name": "wallets", "description": "Internal savings pots funded by split rules."},
    {"name": "beneficiaries", "description": "External bank accounts, with account-name lookup."},
    {"name": "split rules", "description": "Fixed or percentage rules, priorities, lifecycle and dry-run preview."},
    {"name": "splits", "description": "Split executions: automatic on each pay-in, or manual run-now."},
    {"name": "transfers", "description": "Payouts to beneficiaries and their provider attempts."},
    {"name": "dashboard", "description": "Month-to-date summary in one call."},
    {"name": "transactions", "description": "Ledger-backed history, receipts and statements."},
    {"name": "notifications", "description": "In-app notifications and email preferences."},
    {"name": "admin", "description": "Admin console: users, pay-ins, transfers, reconciliation and jobs."},
    {"name": "webhooks", "description": "Provider callbacks. Authenticated by signature, not bearer tokens."},
    {"name": "internal", "description": "Cron-triggered jobs, authenticated with `X-Job-Secret`."},
    {"name": "health", "description": "Liveness and readiness probes."},
]

ERROR_SCHEMA = {
    "type": "object",
    "required": ["error"],
    "properties": {"error": {
        "type": "object",
        "required": ["code", "message"],
        "properties": {
            "code": {"type": "string", "example": "KYC_REQUIRED"},
            "message": {"type": "string", "example": "Complete identity verification first."},
            "details": {"nullable": True, "example": None},
        },
    }},
}

_COMMON = {
    "401": "Missing, invalid or expired token.",
    "403": "Authenticated but not allowed (role, email verification or KYC).",
    "404": "Not found, or not yours.",
    "422": "Validation error. `details` lists each field.",
    "429": "Rate limited. See `Retry-After`.",
}


def install(app: FastAPI) -> None:
    def openapi() -> dict:
        if app.openapi_schema:
            return app.openapi_schema
        schema = get_openapi(title=app.title, version=app.version, description=DESCRIPTION, routes=app.routes,
                             tags=TAGS)
        components = schema.setdefault("components", {})
        components.setdefault("schemas", {})["ErrorResponse"] = ERROR_SCHEMA
        components.setdefault("securitySchemes", {})["JobSecret"] = {
            "type": "apiKey", "in": "header", "name": "X-Job-Secret"}
        ref = {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}}}
        for path, operations in schema["paths"].items():
            for op in operations.values():
                responses = op.setdefault("responses", {})
                codes = ["422", "429"] + (["401", "403", "404"] if op.get("security") or path.startswith("/admin") else [])
                for code in codes:
                    responses.setdefault(code, {"description": _COMMON[code], **ref})
                responses["422"] = {"description": _COMMON["422"], **ref}  # replace FastAPI's HTTPValidationError
                if path.startswith("/internal/"):
                    op["security"] = [{"JobSecret": []}]
        app.openapi_schema = schema
        return schema

    app.openapi = openapi
