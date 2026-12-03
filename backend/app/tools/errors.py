"""Error codes the tool layer reports, and the signal for a transient upstream failure."""

from __future__ import annotations

from enum import StrEnum


class ErrorCode(StrEnum):
    # The call never reached a tool.
    UNKNOWN_TOOL = "UNKNOWN_TOOL"
    INVALID_INPUT = "INVALID_INPUT"
    # A gate refused. The model cannot argue past these: it has to change the session state.
    NOT_VERIFIED = "NOT_VERIFIED"
    CUSTOMER_MISMATCH = "CUSTOMER_MISMATCH"
    PIN_REQUIRED = "PIN_REQUIRED"
    PIN_INCORRECT = "PIN_INCORRECT"
    VERIFICATION_LOCKED = "VERIFICATION_LOCKED"
    NOT_ELIGIBLE = "NOT_ELIGIBLE"
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"
    CONFIRMATION_EXPIRED = "CONFIRMATION_EXPIRED"
    # The tool ran and failed.
    RETRIEVAL_UNAVAILABLE = "RETRIEVAL_UNAVAILABLE"
    UPSTREAM_TIMEOUT = "UPSTREAM_TIMEOUT"
    UPSTREAM_ERROR = "UPSTREAM_ERROR"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class UpstreamFailure(Exception):
    """One attempt failed in a way that may succeed on retry.

    Raised only before a tool commits a side effect, so a retry never repeats one.
    """

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
