"""Request identity, one access log line per request, and a 500 that keeps the id.

Pure ASGI middleware rather than BaseHTTPMiddleware: the request id is bound in the same
task that runs the endpoint, so every log line written by the handler carries it.
"""

import re
import time
import uuid

import structlog
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

REQUEST_ID_HEADER = "X-Request-ID"
# A caller-supplied id is kept only if it is short and plain, so it cannot inject
# fake fields or lines into the logs.
_SAFE_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")

logger = structlog.stdlib.get_logger("vagent.http")


class RequestLoggingMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = Headers(scope=scope).get(REQUEST_ID_HEADER)
        if incoming is not None and _SAFE_REQUEST_ID.fullmatch(incoming):
            request_id = incoming
        else:
            request_id = uuid.uuid4().hex
        status = 500
        response_started = False
        started = time.perf_counter()

        async def send_with_request_id(message: Message) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                status = message["status"]
                response_started = True
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        def access_fields() -> dict[str, object]:
            # Path without the query string: query values may hold personal data.
            return {
                "method": scope["method"],
                "path": scope["path"],
                "status": status,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            }

        with structlog.contextvars.bound_contextvars(request_id=request_id):
            try:
                await self.app(scope, receive, send_with_request_id)
            except Exception:
                logger.exception("request failed", **access_fields())
                if response_started:
                    raise  # too late for a 500; the server closes the connection
                response = JSONResponse(
                    {"detail": "Internal Server Error"},
                    status_code=500,
                    headers={REQUEST_ID_HEADER: request_id},
                )
                # Handled here, not re-raised: the error is logged once, with the id.
                await response(scope, receive, send)
                return
            logger.info("request", **access_fields())
