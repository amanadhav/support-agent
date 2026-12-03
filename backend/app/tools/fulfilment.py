"""Applies a confirmed action to the CRM and builds the receipt the customer keeps.

Everything here is synchronous on purpose. A handler awaits only before it calls fulfil, so
a cancelled or timed-out attempt can never stop halfway through a change.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, assert_never

from app.contracts.domain import Tier
from app.core.redact import mask_email

from . import facts
from .crm import MockCrm
from .formatting import dollars, iso_date, long_date, usd
from .policy import (
    CancelSubscription,
    Effect,
    ExtendTrial,
    LiftLockout,
    RefundCharge,
    RotateApiKey,
    ScheduleChange,
    SendPasswordReset,
    StartPaidPlan,
    SwitchToAnnual,
)
from .records import CustomerRecord, ScheduledChange


@dataclass(frozen=True)
class Fulfilment:
    receipt: dict[str, Any]
    message: str  # what happened, in words the customer can be told


def fulfil(effect: Effect, crm: MockCrm, customer: CustomerRecord) -> Fulfilment:
    customer_id = customer.customer_id
    match effect:
        case RefundCharge(charge_id=charge_id):
            charge = crm.refund_charge(customer_id, charge_id)
            return Fulfilment(
                receipt={
                    "reference": charge.refund_reference,
                    "charge_id": charge_id,
                    "amount_usd": dollars(charge.amount_cents),
                    "method": facts.REFUND_METHOD,
                    "timeline": facts.REFUND_TIMELINE,
                },
                message=(
                    f"Refund of {usd(charge.amount_cents)} for charge {charge_id} issued to "
                    f"the {facts.REFUND_METHOD}. It takes {facts.REFUND_TIMELINE} to arrive."
                ),
            )
        case ExtendTrial(new_end=new_end):
            trial = crm.extend_trial(customer_id, new_end)
            return Fulfilment(
                receipt={
                    "reference": crm.new_reference("TR"),
                    "extension_days": facts.TRIAL_EXTENSION_DAYS,
                    "trial_ends_on": iso_date(trial.ends_at),
                    "further_extensions_available": False,
                },
                message=(
                    f"Pro trial extended by {facts.TRIAL_EXTENSION_DAYS} days. It now ends "
                    f"on {long_date(trial.ends_at)}. No further extension is available."
                ),
            )
        case StartPaidPlan(billing_cycle=cycle, amount_cents=amount, renewal_at=renewal):
            charge = crm.start_paid_plan(customer_id, cycle, amount, renewal)
            return Fulfilment(
                receipt={
                    "reference": crm.new_reference("PL"),
                    "plan": f"Pro {cycle}",
                    "seats": customer.seats,
                    "charge_id": charge.charge_id,
                    "charged_usd": dollars(amount),
                    "effective": "immediately",
                    "next_renewal_on": iso_date(renewal),
                },
                message=(
                    f"The workspace is now on Pro {cycle}. {usd(amount)} was charged today "
                    f"and the plan renews on {long_date(renewal)}."
                ),
            )
        case SwitchToAnnual(amount_cents=amount, renewal_at=renewal):
            charge = crm.switch_to_annual(customer_id, amount, renewal)
            return Fulfilment(
                receipt={
                    "reference": crm.new_reference("PL"),
                    "plan": "Pro annual",
                    "seats": customer.seats,
                    "charge_id": charge.charge_id,
                    "charged_usd": dollars(amount),
                    "effective": "immediately",
                    "next_renewal_on": iso_date(renewal),
                },
                message=(
                    f"Billing switched to Pro annual. {usd(amount)} was charged today after "
                    f"the credit for the current month, and the plan renews on "
                    f"{long_date(renewal)}."
                ),
            )
        case ScheduleChange(target_tier=target, billing_cycle=cycle, effective_at=effective):
            crm.schedule_change(
                customer_id,
                ScheduledChange(target_tier=target, billing_cycle=cycle, effective_at=effective),
            )
            plan = "Free" if target is Tier.FREE else f"Pro {cycle}"
            return Fulfilment(
                receipt={
                    "reference": crm.new_reference("PL"),
                    "plan": plan,
                    "effective_on": iso_date(effective),
                    "charged_usd": 0.0,
                },
                message=(
                    f"The change to {plan} is scheduled for the next renewal on "
                    f"{long_date(effective)}. Nothing changes until then."
                ),
            )
        case CancelSubscription(access_until=access_until):
            crm.cancel_subscription(customer_id, access_until)
            return Fulfilment(
                receipt={
                    "reference": crm.new_reference("CX"),
                    "access_until": iso_date(access_until),
                    "auto_renew": False,
                    "partial_period_refund": False,
                },
                message=(
                    f"The Pro subscription is cancelled. Access continues until "
                    f"{long_date(access_until)} and the plan will not renew."
                ),
            )
        case SendPasswordReset():
            crm.send_password_reset(customer_id)
            return Fulfilment(
                receipt={
                    "reference": crm.new_reference("PW"),
                    "sent_to": mask_email(customer.email),
                    "link_valid_minutes": facts.PASSWORD_RESET_LINK_MINUTES,
                },
                message=(
                    "A password reset link was sent to the email address on the account. It "
                    f"is valid for {facts.PASSWORD_RESET_LINK_MINUTES} minutes."
                ),
            )
        case RotateApiKey():
            # Only the last four characters are reported: the key itself never passes
            # through the model or the transcript.
            suffix, old_key_until = crm.rotate_api_key(customer_id)
            return Fulfilment(
                receipt={
                    "reference": crm.new_reference("AK"),
                    "new_key_ends_with": suffix,
                    "old_key_valid_until": old_key_until.isoformat(),
                    "manage_at": facts.API_KEY_SETTINGS_PATH,
                },
                message=(
                    f"A new API key was issued. Copy it from {facts.API_KEY_SETTINGS_PATH}. "
                    f"The old key keeps working for {facts.API_KEY_GRACE_HOURS} hours."
                ),
            )
        case LiftLockout():
            crm.lift_lockout(customer_id)
            return Fulfilment(
                receipt={"reference": crm.new_reference("UL"), "unlocked": True},
                message="The sign-in lockout was lifted. The customer can sign in again now.",
            )
        case _:
            assert_never(effect)
