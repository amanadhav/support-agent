"""Pure ASGI middleware: request ids with an access log line, and the last-resort error net.

Both are written against the ASGI interface instead of BaseHTTPMiddleware, which wraps
the response in its own task and gets in the way of long-lived event streams.
"""

from __future__ import annotations

import logging
import re

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.clock import monotonic_ms
from app.core.errors import InternalError
from app.core.ids import new_id
from app.core.logging import request_id_var

REQUEST_ID_HEADER = "X-Request-ID"
# Anything else is replaced: the value ends up in logs and in a response header.
_SAFE_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")

logger = logging.getLogger(__name__)
access_logger = logging.getLogger("app.api.access")


class RequestContextMiddleware:
    """Gives every request an id and writes one access log line when it ends.

    The id is taken from the X-Request-ID header when the client sent a well-formed one,
    and generated otherwise. It is returned in the same header and is available to every
    log record through `request_id_var`. For an event stream the log line is written when
    the stream closes, so its latency is the lifetime of the stream. Paths are logged
    without the query string.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        request_id = _incoming_request_id(scope) or new_id("req")
        token = request_id_var.set(request_id)
        started_ms = monotonic_ms()
        status: int | None = None

        async def send_with_request_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            access_logger.info(
                "request finished",
                extra={
                    "method": scope.get("method", "WEBSOCKET"),
                    "path": scope["path"],
                    "status": status,
                    "latency_ms": round(monotonic_ms() - started_ms, 1),
                },
            )
            request_id_var.reset(token)


def _incoming_request_id(scope: Scope) -> str | None:
    candidate = Headers(scope=scope).get(REQUEST_ID_HEADER)
    if candidate is not None and _SAFE_REQUEST_ID.fullmatch(candidate):
        return candidate
    return None


class UnhandledErrorMiddleware:
    """Turns an exception nothing else handled into the contract's INTERNAL error.

    It sits inside the CORS and request context middleware, so the 500 it writes still
    carries CORS headers and the request id, which a handler registered on the framework's
    outermost error layer would not. Details go to the log, never to the client. Once a
    response has started there is nothing left to rewrite, so the exception is passed on
    and the server closes the connection.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception:
            logger.exception(
                "unhandled error", extra={"method": scope["method"], "path": scope["path"]}
            )
            if response_started:
                raise
            error = InternalError()
            response = JSONResponse(
                status_code=error.status_code, content=error.to_response().model_dump()
            )
            await response(scope, receive, send)
