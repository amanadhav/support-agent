from __future__ import annotations

import io
import json
import logging
import sys
from collections.abc import Iterator

import pytest

from app.core import logging as app_logging
from app.core.logging import JsonFormatter, configure_logging, request_id_var
from app.core.redact import REDACTED


@pytest.fixture
def restore_logging() -> Iterator[None]:
    """configure_logging changes process-wide logger state: put it back afterwards."""
    root = logging.getLogger()
    saved_level, saved_handlers = root.level, list(root.handlers)
    uvicorn_state = {
        name: (list(logger.handlers), logger.propagate, logger.disabled)
        for name in ("uvicorn", "uvicorn.error", "uvicorn.access")
        for logger in [logging.getLogger(name)]
    }
    yield
    root.handlers[:] = saved_handlers
    root.setLevel(saved_level)
    app_logging._installed_handler = None
    for name, (handlers, propagate, disabled) in uvicorn_state.items():
        logger = logging.getLogger(name)
        logger.handlers[:] = handlers
        logger.propagate = propagate
        logger.disabled = disabled


def record(message: str, *args: object, **extra: object) -> logging.LogRecord:
    return logging.makeLogRecord(
        {"name": "tests.logging", "levelname": "INFO", "msg": message, "args": args, **extra}
    )


def formatted(log_record: logging.LogRecord) -> dict[str, object]:
    return json.loads(JsonFormatter().format(log_record))


def test_record_becomes_one_json_object_with_core_fields() -> None:
    line = JsonFormatter().format(record("turn %s finished", "turn_1"))

    assert "\n" not in line
    payload = json.loads(line)
    assert payload["message"] == "turn turn_1 finished"
    assert payload["level"] == "INFO"
    assert payload["logger"] == "tests.logging"
    assert payload["ts"].endswith("+00:00")
    assert "request_id" not in payload


def test_request_id_is_added_while_the_context_variable_is_set() -> None:
    token = request_id_var.set("req_123")
    try:
        assert formatted(record("hello"))["request_id"] == "req_123"
    finally:
        request_id_var.reset(token)


def test_extra_fields_are_included_but_cannot_replace_core_fields() -> None:
    payload = formatted(record("request", status=200, latency_ms=12.5, level="FAKE"))

    assert payload["status"] == 200
    assert payload["latency_ms"] == 12.5
    assert payload["level"] == "INFO"


def test_pii_is_redacted_in_messages_extras_and_tracebacks() -> None:
    try:
        raise ValueError("lookup failed for carol@free.example")
    except ValueError:
        log_record = record(
            "refund for %s on card 4242424242424242",
            "bob@startup.example",
            customer={"email": "alice@acme.example", "pin_last2": "42"},
            exc_info=sys.exc_info(),
        )

    payload = formatted(log_record)

    assert payload["message"] == f"refund for b***@startup.example on card {REDACTED}"
    assert payload["customer"] == {"email": "a***@acme.example", "pin_last2": REDACTED}
    assert "c***@free.example" in payload["exception"]
    assert "carol@" not in payload["exception"]


def test_values_that_are_not_json_serialisable_fall_back_to_their_string_form() -> None:
    assert formatted(record("saved", path=io.StringIO))["path"] == str(io.StringIO)


def test_configure_logging_installs_one_json_handler(restore_logging: None) -> None:
    first, second = io.StringIO(), io.StringIO()
    before = len(logging.getLogger().handlers)

    configure_logging("WARNING", stream=first)
    configure_logging("DEBUG", stream=second)
    logging.getLogger("tests.logging").debug("hello %s", "dave@pastdue.example")

    assert len(logging.getLogger().handlers) == before + 1
    assert logging.getLogger().level == logging.DEBUG
    assert first.getvalue() == ""
    assert json.loads(second.getvalue())["message"] == "hello d***@pastdue.example"


def test_configure_logging_routes_uvicorn_through_the_root_handler(restore_logging: None) -> None:
    stream = io.StringIO()
    logging.getLogger("uvicorn.error").addHandler(logging.NullHandler())
    logging.getLogger("uvicorn.error").propagate = False

    configure_logging("INFO", stream=stream)
    logging.getLogger("uvicorn.error").info("Application startup complete.")
    logging.getLogger("uvicorn.access").info("GET /api/health")

    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert [line["message"] for line in lines] == ["Application startup complete."]
    assert lines[0]["logger"] == "uvicorn.error"
