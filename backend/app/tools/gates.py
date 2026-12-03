"""Identity gates. They run in the registry before a tool does, so no prompt can skip them.

Level email (the email on the account matched) allows read-only lookups, a password reset,
and a trial extension. Level pin (the last two PIN digits matched too) is required for the
sensitive actions the canonical facts list: refunds, cancellation, plan changes, API key
rotation, and lifting a lockout.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.contracts.domain import SessionState, VerificationLevel
from app.contracts.interfaces import ToolResult

from .deps import ToolDeps
from .errors import ErrorCode
from .identity import LOCKED_MESSAGE
from .inputs import ActionName
from .results import denied

Gate = Callable[[Any, SessionState, ToolDeps], ToolResult | None]

PIN_ACTIONS: frozenset[ActionName] = frozenset(
    {"issue_refund", "cancel_subscription", "change_plan", "rotate_api_key", "unlock_account"}
)

_NOT_VERIFIED = (
    "No customer is verified in this conversation. Ask for the email address on the account "
    "and call verify_identity before any account lookup or action."
)


def require_verified_customer(
    call: Any, session: SessionState, deps: ToolDeps
) -> ToolResult | None:
    """Account tools: a verified customer on the session, and customer_id must be theirs."""
    customer = session.customer
    if customer is None or customer.verification is VerificationLevel.NONE:
        return denied(ErrorCode.NOT_VERIFIED, _NOT_VERIFIED)
    if call.customer_id != customer.customer_id:
        # Says nothing about whether the other id exists.
        return denied(
            ErrorCode.CUSTOMER_MISMATCH,
            "customer_id is not the customer verified in this conversation. Use the "
            "customer_id returned by verify_identity. To work on a different account, "
            "verify that account's email first.",
        )
    if deps.crm.get(customer.customer_id) is None:
        return denied(
            ErrorCode.NOT_VERIFIED,
            "The verified account could not be loaded. Call verify_identity again.",
        )
    return None


def require_action_clearance(call: Any, session: SessionState, deps: ToolDeps) -> ToolResult | None:
    """execute_action: the account gate, plus level pin for sensitive actions."""
    refusal = require_verified_customer(call, session, deps)
    if refusal is not None:
        return refusal
    customer = session.customer
    if call.action not in PIN_ACTIONS or (
        customer is not None and customer.verification is VerificationLevel.PIN
    ):
        return None
    if deps.pins.is_locked(session.session_id):
        return denied(ErrorCode.VERIFICATION_LOCKED, LOCKED_MESSAGE)
    return denied(
        ErrorCode.PIN_REQUIRED,
        f"{call.action} is a sensitive action and needs PIN verification. Ask the customer "
        "for the last two digits of their 4-digit account PIN, then call verify_identity "
        "with the email and pin_last2 before trying again.",
    )
