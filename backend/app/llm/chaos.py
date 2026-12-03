"""Failure injection for resilience demos and tests, driven by ChaosFlags.

Faults are decided here and raised by the gateway in place of the real provider call, so
they exercise exactly the retry and fallback paths a real outage would.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.contracts.domain import ChaosFlags
from app.contracts.llm import LLMErrorKind


@dataclass(frozen=True)
class Fault:
    kind: LLMErrorKind
    message: str
    delay_s: float = 0.0  # simulated time spent before the failure surfaces


def planned_fault(
    chaos: ChaosFlags | None, *, target_index: int, attempt: int, timeout_delay_s: float
) -> Fault | None:
    """The fault to inject for this attempt, if any.

    `target_index` is the position in the call's target chain and `attempt` is 1-based
    within that target. Only `llm_all_down` reaches past the first target.
    """
    if chaos is None:
        return None
    if chaos.llm_all_down:
        return Fault(LLMErrorKind.CONNECTION, "chaos: every model target is unreachable")
    if target_index != 0:
        return None
    if chaos.llm_timeout:
        return Fault(
            LLMErrorKind.TIMEOUT,
            "chaos: the model did not answer in time",
            delay_s=timeout_delay_s,
        )
    if chaos.llm_rate_limit:
        return Fault(LLMErrorKind.RATE_LIMIT, "chaos: the model answered 429")
    if chaos.llm_server_error and attempt == 1:
        return Fault(LLMErrorKind.SERVER_ERROR, "chaos: the model answered 500")
    return None
