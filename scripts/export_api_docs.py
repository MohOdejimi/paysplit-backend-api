import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.main import app  # noqa: E402

LOGIN_SCRIPT = [
    "const body = pm.response.json();",
    "if (body.access_token) {",
    "  pm.collectionVariables.set(pm.info.requestName.startsWith('Admin') ? 'admin_token' : 'access_token', body.access_token);",
    "  if (body.refresh_token) pm.collectionVariables.set('refresh_token', body.refresh_token);",
    "}",
]
EXAMPLES = {
    "/auth/register": {"first_name": "Ada", "last_name": "Lovelace", "email": "{{email}}", "password": "{{password}}",
                       "confirm_password": "{{password}}"},
    "/auth/login": {"email": "{{email}}", "password": "{{password}}"},
    "/auth/verify-email": {"email": "{{email}}", "code": "123456"},
    "/auth/refresh": {"refresh_token": "{{refresh_token}}"},
    "/admin/auth/login": {"email": "{{admin_email}}", "password": "{{admin_password}}"},
    "/admin/payins": {"user_id": "{{user_id}}", "amount": 60000000},
    "/wallets": {"name": "Savings", "category": "savings", "target_amount": 100000000},
    "/split-rules": {"name": "10% savings", "destination_type": "wallet", "destination_id": "{{wallet_id}}",
                     "method": "percentage", "percentage_bps": 1000, "priority": 1, "activate": True},
    "/beneficiaries/resolve": {"bank_code": "044", "account_number": "0690000032"},
    "/me/salary-date": {"day": 25, "timezone": "Africa/Lagos"},
    "/kyc/identity": {"id_type": "NIN", "id_number": "{{nin}}", "first_name": "{{first_name}}",
                      "last_name": "{{last_name}}", "date_of_birth": "1990-01-01", "consent": True},
    "/salary-account": {"nin": "{{nin}}"},
    "/splits/run-now": None,
    "/beneficiaries": {"bank_code": "044", "account_number": "0690000032", "nickname": "Mum", "category": "family"},
}
PUBLIC_TAGS = {"webhooks", "internal", "health"}


def _example(schema: dict, components: dict, depth: int = 0):
    if "$ref" in schema:
        return _example(components[schema["$ref"].rsplit("/", 1)[1]], components, depth)
    if depth > 4:
        return None
    if "example" in schema:
        return schema["example"]
    if "default" in schema:
        return schema["default"]
    for key in ("anyOf", "oneOf", "allOf"):
        if key in schema:
            options = [s for s in schema[key] if s.get("type") != "null"]
            return _example(options[0], components, depth) if options else None
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object":
        return {k: _example(v, components, depth + 1) for k, v in schema.get("properties", {}).items()
                if k in schema.get("required", [])}
    if kind == "array":
        return []
    return {"integer": 0, "number": 0, "boolean": False}.get(kind, "string")


def postman(spec: dict) -> dict:
    components = spec["components"]["schemas"]
    folders: dict[str, list] = {}
    for path, operations in spec["paths"].items():
        for method, op in operations.items():
            tag = (op.get("tags") or ["other"])[0]
            url_path = re.sub(r"\{([^}]+)\}", r"{{\1}}", path)
            request: dict = {
                "method": method.upper(),
                "url": {"raw": "{{base_url}}" + url_path, "host": ["{{base_url}}"],
                        "path": [p for p in url_path.split("/") if p]},
                "header": [],
                "description": op.get("description", ""),
            }
            if tag in PUBLIC_TAGS or not op.get("security"):
                request["auth"] = {"type": "noauth"}
            elif path.startswith("/admin"):
                request["auth"] = {"type": "bearer", "bearer": [{"key": "token", "value": "{{admin_token}}"}]}
            if path.startswith("/internal/"):
                request["header"].append({"key": "X-Job-Secret", "value": "{{job_secret}}"})
            if path == "/splits/run-now":
                request["header"].append({"key": "Idempotency-Key", "value": "{{$guid}}"})
            body = op.get("requestBody", {}).get("content", {})
            if "application/json" in body:
                example = EXAMPLES.get(path) or _example(body["application/json"]["schema"], components)
                request["body"] = {"mode": "raw", "raw": json.dumps(example, indent=2),
                                   "options": {"raw": {"language": "json"}}}
            item = {"name": op.get("summary", f"{method.upper()} {path}"), "request": request}
            if path in ("/auth/login", "/auth/refresh", "/admin/auth/login"):
                item["event"] = [{"listen": "test", "script": {"type": "text/javascript", "exec": LOGIN_SCRIPT}}]
            folders.setdefault(tag, []).append(item)
    variables = ["base_url", "email", "password", "admin_email", "admin_password", "access_token", "admin_token",
                 "refresh_token", "job_secret", "user_id", "wallet_id", "beneficiary_id", "rule_id", "split_id",
                 "transaction_id", "transfer_id", "payment_id", "notification_id", "issue_id", "name", "nin", "first_name",
                 "last_name"]
    defaults = {"base_url": "https://paysplit-api-8vyu.onrender.com", "email": "ada@example.com",
                "password": "Str0ng-Passw0rd!"}
    return {
        "info": {"name": "PaySplit API", "description": "Generated from openapi.json by scripts/export_api_docs.py. "
                 "Login requests store tokens in collection variables automatically.",
                 "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"},
        "auth": {"type": "bearer", "bearer": [{"key": "token", "value": "{{access_token}}"}]},
        "variable": [{"key": k, "value": defaults.get(k, "")} for k in variables],
        "item": [{"name": tag, "item": items} for tag, items in folders.items()],
    }


def main() -> None:
    spec = app.openapi()
    spec["servers"] = [{"url": "https://paysplit-api-8vyu.onrender.com", "description": "Render (sandbox)"},
                       {"url": "http://localhost:8000", "description": "Local"}]
    (ROOT / "openapi.json").write_text(json.dumps(spec, indent=2) + "\n")
    (ROOT / "docs" / "postman_collection.json").write_text(json.dumps(postman(spec), indent=2) + "\n")
    print(f"{len(spec['paths'])} paths written to openapi.json and docs/postman_collection.json")


if __name__ == "__main__":
    main()
