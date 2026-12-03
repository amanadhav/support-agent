from __future__ import annotations

import pytest

from app.core.errors import (
    ApiError,
    ChaosDisabled,
    InternalError,
    InvalidRequest,
    SessionNotFound,
    TraceNotFound,
)


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (InvalidRequest("message: field required"), 422, "INVALID_REQUEST"),
        (SessionNotFound("sess_1"), 404, "SESSION_NOT_FOUND"),
        (TraceNotFound("turn_1"), 404, "TRACE_NOT_FOUND"),
        (ChaosDisabled(), 403, "CHAOS_DISABLED"),
        (InternalError(), 500, "INTERNAL"),
    ],
)
def test_errors_map_to_the_contract_status_and_code(
    error: ApiError, status: int, code: str
) -> None:
    assert error.status_code == status
    assert error.to_response().model_dump() == {"error": {"code": code, "message": error.message}}
    assert str(error) == error.message


def test_not_found_messages_name_the_missing_resource() -> None:
    assert "sess_abc" in SessionNotFound("sess_abc").message
    assert "turn_abc" in TraceNotFound("turn_abc").message


def test_default_message_is_used_when_none_is_given() -> None:
    assert InvalidRequest().message == InvalidRequest.default_message
    assert InternalError().message == ApiError.default_message
