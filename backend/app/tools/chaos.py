"""Failure injection for demos and tests, driven by the ChaosFlags on the ToolContext."""

from __future__ import annotations

from app.contracts.domain import ChaosFlags

from .errors import ErrorCode, UpstreamFailure


def injected_failure(chaos: ChaosFlags, tool_name: str, attempt: int) -> UpstreamFailure | None:
    """The failure to raise for this attempt, if the flags call for one.

    once fails the first attempt of each matching call, so the registry's own retry is
    what recovers it. always fails every attempt, so retries run out. A target limits
    either mode to one tool. Deciding per call keeps this stateless and predictable.
    """
    if chaos.tool_failure == "off":
        return None
    if chaos.tool_failure_target is not None and chaos.tool_failure_target != tool_name:
        return None
    if chaos.tool_failure == "once" and attempt > 1:
        return None
    return UpstreamFailure(
        ErrorCode.UPSTREAM_ERROR,
        f"The system behind {tool_name} answered 503 Service Unavailable (simulated).",
    )
