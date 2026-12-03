"""Structured JSON logging with a request id carried in a context variable.

Policy: log metadata (ids, statuses, sizes, timings), never message bodies. As a safety
net the formatter runs every message, extra field, and traceback through
`app.core.redact`, so an email address or a card-like number that slips into a log call
is masked before it leaves the process.
"""

from __future__ import annotations

import json
import logging
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, TextIO

from .redact import redact_payload, redact_text

# Set by the API middleware for the lifetime of one request. Tasks started while it is
# set (for example the event stream pump) inherit it.
request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

_STANDARD_ATTRIBUTES = frozenset(logging.makeLogRecord({}).__dict__) | {"message", "asctime"}
_UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")

_installed_handler: logging.Handler | None = None


class JsonFormatter(logging.Formatter):
    """One JSON object per line: ts, level, logger, message, request_id, then extras."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_text(record.getMessage()),
        }
        request_id = request_id_var.get()
        if request_id is not None:
            payload["request_id"] = request_id
        extras = {
            key: value
            for key, value in record.__dict__.items()
            if key not in _STANDARD_ATTRIBUTES and key not in payload
        }
        payload.update(redact_payload(extras))
        if record.exc_info:
            payload["exception"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO", *, stream: TextIO | None = None) -> None:
    """Send every log record through one JSON handler on the root logger.

    Safe to call more than once: the handler installed by an earlier call is replaced.
    Uvicorn's own handlers are removed so its records share the format, and its access
    log is silenced because the API middleware writes one access line per request that
    also carries the request id and latency.
    """
    global _installed_handler
    root = logging.getLogger()
    if _installed_handler is not None:
        root.removeHandler(_installed_handler)
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    root.setLevel(level)
    _installed_handler = handler

    for name in _UVICORN_LOGGERS:
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
    logging.getLogger("uvicorn.access").disabled = True
