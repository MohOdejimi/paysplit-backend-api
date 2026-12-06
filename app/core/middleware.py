import json
import logging
import re
import time
import uuid

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import settings
from app.core.errors import error_body
from app.core.logging import request_id_var

logger = logging.getLogger("paysplit.access")
_VALID_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
_DOCS = ("/docs", "/redoc", "/openapi.json")


def _security_headers(path: str) -> list[tuple[bytes, bytes]]:
    headers = [(b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"),
               (b"referrer-policy", b"no-referrer"), (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
               (b"cross-origin-opener-policy", b"same-origin")]
    if not path.startswith(_DOCS):  # Swagger UI needs its CDN scripts
        headers += [(b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'"),
                    (b"cache-control", b"no-store")]
    if settings.environment == "production":
        headers.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
    return headers


class RequestContextMiddleware:
    """Request id (X-Request-ID in and out), security headers, a body size cap and one access log line per request.
    Pure ASGI so it doesn't buffer streaming responses."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        incoming = headers.get(b"x-request-id", b"").decode("latin-1")
        request_id = incoming if _VALID_ID.match(incoming) else uuid.uuid4().hex
        token = request_id_var.set(request_id)
        path, started, status = scope["path"], time.perf_counter(), 500
        limit = settings.max_request_bytes

        started_response = False

        async def send_with_headers(message: Message) -> None:
            nonlocal status, started_response
            if message["type"] == "http.response.start":
                status, started_response = message["status"], True
                message["headers"] = [*message.get("headers", []), (b"x-request-id", request_id.encode()),
                                      *_security_headers(path)]
            await send(message)

        async def error(status_code: int, code: str, message: str, details: dict | None = None) -> None:
            body = json.dumps(error_body(code, message, details)).encode()
            await send_with_headers({"type": "http.response.start", "status": status_code,
                                     "headers": [(b"content-type", b"application/json"),
                                                 (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})

        received = 0

        async def capped_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _BodyTooLarge
            return message

        try:
            length = headers.get(b"content-length")
            if length and length.isdigit() and int(length) > limit:
                await error(413, "PAYLOAD_TOO_LARGE", f"Request body is larger than {limit} bytes.")
                return
            try:
                await self.app(scope, capped_receive, send_with_headers)
            except _BodyTooLarge:
                await error(413, "PAYLOAD_TOO_LARGE", f"Request body is larger than {limit} bytes.")
            except Exception:
                # Answer here, inside the request context, so the 500 carries the request id and headers.
                logger.exception("Unhandled error on %s %s", scope["method"], path)
                if started_response:
                    raise
                await error(500, "INTERNAL_ERROR", "Something went wrong. Quote the request id if you contact support.",
                            {"request_id": request_id})
        finally:
            logger.info("%s %s %s", scope["method"], path, status, extra={
                "method": scope["method"], "path": path, "status": status,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1)})
            request_id_var.reset(token)


class _BodyTooLarge(Exception):
    pass
