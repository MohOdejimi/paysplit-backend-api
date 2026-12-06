import json
import logging
import re
import uuid

import pytest

from app.core.config import settings
from app.core.logging import JsonFormatter, RedactingFilter, redact
from app.main import app

PUBLIC = {
    "/health", "/ready", "/health/ready", "/banks",
    "/auth/register", "/auth/verify-email", "/auth/verify-email/resend", "/auth/login", "/auth/refresh",
    "/auth/password-policy",
    "/auth/password/forgot", "/auth/password/reset",
    "/admin/auth/login", "/admin/auth/password/forgot", "/admin/auth/password/reset",
}
PUBLIC_PREFIXES = ("/webhooks/", "/internal/jobs/", "/docs", "/redoc", "/openapi")


def _routes():
    for path, operations in app.openapi()["paths"].items():
        for method in operations:
            yield method.upper(), path


def test_every_private_route_needs_a_token(client):
    checked = 0
    for method, path in _routes():
        if path in PUBLIC or path.startswith(PUBLIC_PREFIXES):
            continue
        url = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path)
        r = client.request(method, url, json={})
        assert r.status_code == 401, f"{method} {path} -> {r.status_code}"
        assert r.json()["error"]["code"] in ("NOT_AUTHENTICATED", "INVALID_TOKEN", "UNAUTHORIZED"), path
        checked += 1
    assert checked > 60


def test_public_route_list_is_current():
    paths = {p for _, p in _routes()}
    assert PUBLIC - paths <= {"/health/ready"}, PUBLIC - paths


def test_security_headers_and_request_id(client):
    r = client.get("/health")
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
    assert "default-src 'none'" in r.headers["content-security-policy"]
    assert re.fullmatch(r"[0-9a-f]{32}", r.headers["x-request-id"])
    assert client.get("/health", headers={"X-Request-ID": "client-req-1234"}).headers["x-request-id"] == "client-req-1234"
    assert client.get("/health", headers={"X-Request-ID": "bad id!"}).headers["x-request-id"] != "bad id!"
    assert "content-security-policy" not in client.get("/docs").headers


def test_request_size_limit(client, monkeypatch):
    monkeypatch.setattr(settings, "max_request_bytes", 1000)
    r = client.post("/auth/login", content=b"x" * 2000, headers={"content-type": "application/json"})
    assert r.status_code == 413 and r.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
    assert r.headers["x-request-id"]


def test_errors_use_one_envelope(client):
    r = client.get("/nope")
    assert r.status_code == 404 and set(r.json()["error"]) == {"code", "message", "details"}
    r = client.post("/auth/login", json={"email": "not-an-email"})
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_unhandled_errors_hide_internals(client, monkeypatch):
    from fastapi.testclient import TestClient

    from app.services import auth_service

    def boom(*a, **k):
        raise RuntimeError("secret internals")

    monkeypatch.setattr(auth_service, "login", boom)
    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.post("/auth/login", json={"email": "a@b.co", "password": "whatever-123"})
    assert r.status_code == 500 and "secret" not in r.text
    assert r.json()["error"]["code"] == "INTERNAL_ERROR" and r.json()["error"]["details"]["request_id"]


@pytest.mark.parametrize("origin,allowed", [("https://app.paysplit.dev", True), ("https://evil.example", False)])
def test_cors_allowlist(monkeypatch, origin, allowed):
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.testclient import TestClient
    from starlette.applications import Starlette

    inner = Starlette()
    wrapped = CORSMiddleware(inner, allow_origins=["https://app.paysplit.dev"], allow_methods=["GET"])
    r = TestClient(wrapped).options("/", headers={"Origin": origin, "Access-Control-Request-Method": "GET"})
    assert (r.headers.get("access-control-allow-origin") == origin) is allowed
    monkeypatch.setattr(settings, "cors_origins", " https://a.dev/, https://b.dev ")
    assert settings.cors_origin_list == ["https://a.dev", "https://b.dev"]


def test_logs_are_json_and_redacted():
    assert redact("ada@paysplit.dev paid 0690000032 nin 12345678901 Bearer abc.def") == \
        "[email] paid [number] nin [number] Bearer [token]"
    record = logging.makeLogRecord({"name": "t", "levelname": "INFO", "msg": "user %s", "args": ("ada@x.io",)})
    RedactingFilter().filter(record)
    line = json.loads(JsonFormatter().format(record))
    assert line["msg"] == "user [email]" and "request_id" in line


def test_readiness(client, monkeypatch):
    r = client.get("/ready", params={"providers": False})
    assert r.status_code == 200 and r.json() == {"status": "ok", "database": "up"}
    import app.main as main
    monkeypatch.setattr(main, "_provider_status", lambda name, configured: "down")
    assert client.get("/ready").json()["status"] == "degraded"


def test_openapi_documents_errors_and_auth():
    spec = app.openapi()
    assert "ErrorResponse" in spec["components"]["schemas"]
    assert {"HTTPBearer", "JobSecret"} <= set(spec["components"]["securitySchemes"])
    login = spec["paths"]["/wallets"]["post"]["responses"]
    assert login["401"]["content"]["application/json"]["schema"]["$ref"].endswith("/ErrorResponse")
    assert spec["paths"]["/internal/jobs/{name}"]["post"]["security"] == [{"JobSecret": []}]
    assert {t["name"] for t in spec["tags"]} >= {op["tags"][0] for p in spec["paths"].values() for op in p.values()}


def test_exported_openapi_is_current():
    import pathlib

    exported = json.loads((pathlib.Path(__file__).parents[2] / "openapi.json").read_text())
    assert set(exported["paths"]) == set(app.openapi()["paths"]), "run python scripts/export_api_docs.py"


def test_sentry_init_accepts_our_options():
    import sentry_sdk

    from app.main import init_sentry

    try:
        init_sentry("https://public@example.ingest.sentry.io/1")
        options = sentry_sdk.get_client().options
        assert options["data_collection"]["user_info"] is False
        assert options["data_collection"]["http_bodies"] == []
    finally:
        sentry_sdk.init(dsn=None)
