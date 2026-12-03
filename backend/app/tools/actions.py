"""The execute_action tool: eligibility, then a two-phase confirmation, then the change.

No side effect happens on the call that proposes it. The first eligible call stores a
PendingAction on the session and returns needs_confirmation. The change is applied only by
a later call for the same request, made either in a later turn than the proposal or with
the action id the customer confirmed on the card. Eligibility and terms are checked again
at that point, so what runs is exactly what the customer saw.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from app.contracts.domain import PendingAction, SessionState
from app.contracts.interfaces import ActionOutcome, ToolContext, ToolResult
from app.core.ids import new_id

from .customer_context import refresh_customer
from .deps import ToolDeps
from .errors import ErrorCode
from .fulfilment import fulfil
from .inputs import (
    ActionCall,
    ActionName,
    CancelParams,
    ChangePlanCall,
    IssueRefundCall,
    RefundParams,
)
from .policy import Eligible, Ineligible, evaluate
from .records import CustomerRecord
from .results import denied, ok

CHECKING: dict[ActionName, str] = {
    "issue_refund": "Checking refund eligibility",
    "extend_trial": "Checking trial extension eligibility",
    "change_plan": "Checking plan change options",
    "cancel_subscription": "Checking cancellation terms",
    "reset_password": "Preparing the password reset",
    "rotate_api_key": "Checking API key access",
    "unlock_account": "Checking the account lockout",
}
APPLYING: dict[ActionName, str] = {
    "issue_refund": "Issuing the refund",
    "extend_trial": "Extending the trial",
    "change_plan": "Updating the plan",
    "cancel_subscription": "Cancelling the subscription",
    "reset_password": "Sending the reset link",
    "rotate_api_key": "Rotating the API key",
    "unlock_account": "Lifting the lockout",
}


async def execute_action(call: ActionCall, ctx: ToolContext, deps: ToolDeps) -> ToolResult:
    session = ctx.session
    record = deps.crm.require(call.customer_id)
    pending = session.pending_action
    confirming = pending if pending is not None and _same_request(call, pending) else None

    if confirming is not None:
        if _expired(confirming, deps.crm.now()):
            return _expire(session, confirming)
        confirmed_on_card = ctx.confirmed_action_id == confirming.action_id
        if not confirmed_on_card and ctx.turn_index <= confirming.proposed_turn:
            return _still_waiting(confirming)
        # Last await before the change, so nothing can interrupt between check and commit.
        await ctx.progress(APPLYING[call.action], 0.8)

    now = deps.crm.now()
    decision = evaluate(call, record, now)
    if isinstance(decision, Ineligible):
        return _refuse(session, call, decision, confirming)
    if confirming is not None and _terms_unchanged(confirming, call, decision):
        return _apply(session, call, record, decision, confirming, deps)
    return _propose(session, call, decision, now, ctx.turn_index, deps)


def cancel_pending(session: SessionState) -> ActionOutcome | None:
    """Drop the pending action because the customer declined. None when nothing is pending."""
    pending = session.pending_action
    if pending is None:
        return None
    session.pending_action = None
    return ActionOutcome(
        action_id=pending.action_id,
        action=pending.action,
        status="cancelled",
        message="Cancelled at the customer's request. Nothing was changed.",
    )


# --------------------------------------------------------------------------- outcomes


def _propose(
    session: SessionState,
    call: ActionCall,
    decision: Eligible,
    now: datetime,
    turn_index: int,
    deps: ToolDeps,
) -> ToolResult:
    replaced = session.pending_action
    action = PendingAction(
        action_id=new_id("act"),
        action=call.action,
        params=_pending_params(call, decision),
        summary=decision.summary,
        proposed_turn=turn_index,
        created_at=now,
        expires_at=now + timedelta(seconds=deps.settings.confirmation_ttl_s),
    )
    session.pending_action = action
    data: dict[str, Any] = {
        "needs_confirmation": True,
        "action_id": action.action_id,
        "action": action.action,
        "summary": action.summary,
        "expires_at": action.expires_at.isoformat() if action.expires_at else None,
        "next_step": (
            "Nothing has been done yet. Read the summary to the customer and ask them to "
            "confirm. After they agree in a later message, call execute_action again with "
            "the same action, customer_id, and params."
        ),
    }
    if replaced is not None:
        data["replaced_action_id"] = replaced.action_id
    return ToolResult(status="needs_confirmation", data=data, proposed_action=action)


def _apply(
    session: SessionState,
    call: ActionCall,
    record: CustomerRecord,
    decision: Eligible,
    confirming: PendingAction,
    deps: ToolDeps,
) -> ToolResult:
    done = fulfil(decision.effect, deps.crm, record)
    session.pending_action = None
    customer = refresh_customer(session, record, deps.crm.now())
    outcome = ActionOutcome(
        action_id=confirming.action_id,
        action=call.action,
        status="executed",
        receipt=done.receipt,
        message=done.message,
    )
    return ok(
        {
            "executed": True,
            "action_id": confirming.action_id,
            "action": call.action,
            "message": done.message,
            "receipt": done.receipt,
        },
        customer=customer,
        action_outcome=outcome,
    )


def _refuse(
    session: SessionState,
    call: ActionCall,
    decision: Ineligible,
    confirming: PendingAction | None,
) -> ToolResult:
    outcome: ActionOutcome | None = None
    if confirming is not None:
        # The account changed after the proposal. The card must not stay confirmable.
        session.pending_action = None
        outcome = ActionOutcome(
            action_id=confirming.action_id,
            action=confirming.action,
            status="failed",
            message=decision.reason,
        )
    message = decision.reason
    if decision.escalate:
        message += " The right next step is to offer a handover with escalate_to_human."
    return denied(
        ErrorCode.NOT_ELIGIBLE,
        message,
        data={
            "eligible": False,
            "action": call.action,
            "escalation_recommended": decision.escalate,
            **decision.details,
        },
        action_outcome=outcome,
    )


def _still_waiting(pending: PendingAction) -> ToolResult:
    return denied(
        ErrorCode.CONFIRMATION_REQUIRED,
        "This action was proposed in this turn and the customer has not confirmed it yet. "
        "Nothing has been done. Ask the customer to confirm the summary, and call "
        "execute_action again only after they agree in a later message.",
        data={"action_id": pending.action_id, "summary": pending.summary},
    )


def _expire(session: SessionState, pending: PendingAction) -> ToolResult:
    session.pending_action = None
    message = "The confirmation window closed before the customer confirmed. Nothing was done."
    return denied(
        ErrorCode.CONFIRMATION_EXPIRED,
        f"{message} Call execute_action again to propose the action afresh, then ask the "
        "customer to confirm.",
        data={"action_id": pending.action_id},
        action_outcome=ActionOutcome(
            action_id=pending.action_id, action=pending.action, status="expired", message=message
        ),
    )


# --------------------------------------------------------------------------- matching


def _request_key(call: ActionCall) -> dict[str, Any]:
    """The params that make two calls the same request. Free-text reasons do not count."""
    if isinstance(call, IssueRefundCall):
        return {"charge_id": call.params.charge_id}
    if isinstance(call, ChangePlanCall):
        key: dict[str, Any] = {"target_tier": call.params.target_tier}
        if call.params.target_tier == "pro" and call.params.billing_cycle is not None:
            key["billing_cycle"] = call.params.billing_cycle
        return key
    return {}


def _same_request(call: ActionCall, pending: PendingAction) -> bool:
    return (
        pending.action == call.action
        and pending.params.get("customer_id") == call.customer_id
        and all(pending.params.get(key) == value for key, value in _request_key(call).items())
    )


def _pending_params(call: ActionCall, decision: Eligible) -> dict[str, Any]:
    params: dict[str, Any] = {"customer_id": call.customer_id, **decision.terms}
    if isinstance(call.params, RefundParams | CancelParams):
        params["reason"] = call.params.reason
    return params


def _terms_unchanged(pending: PendingAction, call: ActionCall, decision: Eligible) -> bool:
    """True when a fresh evaluation offers exactly the terms the customer was shown."""
    shown = {key: value for key, value in pending.params.items() if key != "reason"}
    return shown == {"customer_id": call.customer_id, **decision.terms}


def _expired(pending: PendingAction, now: datetime) -> bool:
    return pending.expires_at is not None and now >= pending.expires_at
