"""Constructors for the three kinds of ToolResult a tool returns besides a proposal."""

from __future__ import annotations

from typing import Any

from app.contracts.domain import ToolError
from app.contracts.interfaces import ToolResult

from .errors import ErrorCode


def ok(data: dict[str, Any], **side_effects: Any) -> ToolResult:
    return ToolResult(status="ok", data=data, **side_effects)


def denied(
    code: ErrorCode, message: str, *, data: dict[str, Any] | None = None, **side_effects: Any
) -> ToolResult:
    """A gate or policy refused. Retrying the same call cannot help."""
    return ToolResult(
        status="denied",
        data=data or {},
        error=ToolError(code=code.value, message=message, retryable=False),
        **side_effects,
    )


def failed(code: ErrorCode, message: str, *, retryable: bool = False) -> ToolResult:
    """The call could not be carried out. retryable marks failures that are transient."""
    return ToolResult(
        status="error",
        error=ToolError(code=code.value, message=message, retryable=retryable),
    )
