"""The verify_identity tool: email match for level email, PIN digits for level pin."""

from __future__ import annotations

from app.contracts.domain import CustomerContext, SessionState, VerificationLevel
from app.contracts.interfaces import ActionOutcome, ToolContext, ToolResult

from . import facts
from .deps import ToolDeps
from .errors import ErrorCode
from .inputs import VerifyIdentityInput
from .pin_attempts import PinAttemptTracker
from .records import CustomerRecord
from .results import denied, ok

LOCKED_MESSAGE = (
    "PIN verification is locked for this conversation after "
    f"{facts.PIN_MAX_ATTEMPTS} incorrect attempts. Do not ask for the PIN again. Offer to "
    "hand the case to a human agent with escalate_to_human."
)


async def verify_identity(
    call: VerifyIdentityInput, ctx: ToolContext, deps: ToolDeps
) -> ToolResult:
    session = ctx.session
    wants_pin = call.pin_last2 is not None
    # Checked before the lookup so a locked session learns nothing more about any account.
    if wants_pin and deps.pins.is_locked(session.session_id):
        return _locked()

    await ctx.progress("Matching the email on file", 0.5)
    record = deps.crm.find_by_email(call.email)
    if record is None:
        return ok(
            {
                "verified": False,
                "message": (
                    "Those details could not be verified. Ask the customer to double-check "
                    "the email address on their account. Do not say whether an account "
                    "exists."
                ),
            }
        )

    level = VerificationLevel.EMAIL
    if call.pin_last2 is not None:
        await ctx.progress("Checking the PIN digits", 0.8)
        if not record.pin_matches(call.pin_last2):
            return _wrong_pin(session, record, deps.pins)
        level = VerificationLevel.PIN

    return _grant(session, record, level)


def _wrong_pin(
    session: SessionState, record: CustomerRecord, pins: PinAttemptTracker
) -> ToolResult:
    remaining = pins.record_failure(session.session_id)
    if remaining == 0:
        return _locked()
    current = session.customer
    kept = current.verification if current and current.customer_id == record.customer_id else None
    return denied(
        ErrorCode.PIN_INCORRECT,
        "Those PIN digits do not match the account. Ask the customer to check the last two "
        f"digits of their 4-digit PIN. Attempts remaining: {remaining}. Sensitive actions "
        "stay unavailable until the PIN is verified.",
        data={
            "pin_verified": False,
            "pin_attempts_remaining": remaining,
            "level": (kept or VerificationLevel.NONE).value,
        },
    )


def _locked() -> ToolResult:
    return denied(
        ErrorCode.VERIFICATION_LOCKED,
        LOCKED_MESSAGE,
        data={"pin_verified": False, "pin_attempts_remaining": 0, "locked": True},
    )


def _grant(session: SessionState, record: CustomerRecord, level: VerificationLevel) -> ToolResult:
    previous = session.customer
    same_customer = previous is not None and previous.customer_id == record.customer_id
    if previous is not None and same_customer and previous.verification is VerificationLevel.PIN:
        # Confirming the email again must not throw away a PIN verification already earned.
        level = VerificationLevel.PIN

    customer = CustomerContext(
        customer_id=record.customer_id,
        name=record.name,
        email=record.email,
        company=record.company,
        tier=record.tier,
        verification=level,
        subscription_status=previous.subscription_status if previous and same_customer else None,
        contract_status=previous.contract_status if previous and same_customer else None,
    )
    session.customer = customer

    dropped: ActionOutcome | None = None
    if not same_customer and session.pending_action is not None:
        # A proposal made for one account must not survive a switch to another.
        stale = session.pending_action
        session.pending_action = None
        dropped = ActionOutcome(
            action_id=stale.action_id,
            action=stale.action,
            status="cancelled",
            message="Cancelled because a different customer was verified.",
        )

    data = {
        "verified": True,
        "customer_id": record.customer_id,
        "name": record.name,
        "company": record.company,
        "tier": record.tier.value,
        "level": level.value,
        "next_step": (
            "Sensitive actions are available."
            if level is VerificationLevel.PIN
            else "Read-only lookups, a password reset, and a trial extension are available. "
            "Refunds, cancellation, plan changes, API key rotation, and lifting a lockout "
            "also need pin_last2."
        ),
    }
    return ok(
        data,
        customer=customer if customer != previous else None,
        action_outcome=dropped,
    )
