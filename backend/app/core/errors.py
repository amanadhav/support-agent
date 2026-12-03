"""Error types shared by the API layer and the composition root.

`ApiError` subclasses map one to one to the error shape and codes in docs/CONTRACT.md:
`{"error": {"code": str, "message": str}}` with a matching HTTP status.
"""

from __future__ import annotations

from typing import ClassVar

from pydantic import BaseModel


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    """Body of every error answered outside an event stream."""

    error: ErrorDetail


class ApiError(Exception):
    """Base of every error the API reports to a client. Subclasses fix the status and code."""

    status_code: ClassVar[int] = 500
    code: ClassVar[str] = "INTERNAL"
    default_message: ClassVar[str] = "Something went wrong on our side. Please try again."

    def __init__(self, message: str | None = None) -> None:
        self.message = message or self.default_message
        super().__init__(self.message)

    def to_response(self) -> ErrorResponse:
        return ErrorResponse(error=ErrorDetail(code=self.code, message=self.message))


class InvalidRequest(ApiError):
    status_code = 422
    code = "INVALID_REQUEST"
    default_message = "The request is not valid."


class SessionNotFound(ApiError):
    status_code = 404
    code = "SESSION_NOT_FOUND"

    def __init__(self, session_id: str) -> None:
        super().__init__(f"Session {session_id} does not exist or has expired.")
        self.session_id = session_id


class TraceNotFound(ApiError):
    status_code = 404
    code = "TRACE_NOT_FOUND"

    def __init__(self, turn_id: str) -> None:
        super().__init__(f"No trace is stored for turn {turn_id}.")
        self.turn_id = turn_id


class ChaosDisabled(ApiError):
    status_code = 403
    code = "CHAOS_DISABLED"
    default_message = "Failure injection is disabled on this server."


class InternalError(ApiError):
    """An unexpected failure. The message never carries exception details."""


class ConfigurationError(Exception):
    """The settings ask for something this build cannot provide. Raised at startup."""
