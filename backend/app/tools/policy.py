"""Eligibility rules for execute_action.

A small policy engine: pure functions from (customer record, request, now) to a Decision.
Eligible carries the customer-facing summary, the terms the customer is agreeing to, and a
typed Effect that app.tools.fulfilment applies once the customer confirms. Ineligible
carries the reason to explain and whether a human is the right next step.

Nothing here trusts the model. A refund is a duplicate refund only when billing flagged the
charge, never because the request says so. Day counts use calendar days in UTC.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, assert_never

from app.contracts.domain import Tier

from . import facts
from .formatting import days_between, dollars, iso_date, long_date, usd
from .inputs import (
    ActionCall,
    CancelSubscriptionCall,
    ChangePlanCall,
    ExtendTrialCall,
    IssueRefundCall,
    ResetPasswordCall,
    RotateApiKeyCall,
    UnlockAccountCall,
)
from .records import BillingCycle, CustomerRecord

# --------------------------------------------------------------------------- effects


@dataclass(frozen=True)
class RefundCharge:
    charge_id: str


@dataclass(frozen=True)
class ExtendTrial:
    new_end: datetime


@dataclass(frozen=True)
class StartPaidPlan:
    billing_cycle: BillingCycle
    amount_cents: int
    renewal_at: datetime


@dataclass(frozen=True)
class SwitchToAnnual:
    amount_cents: int
    renewal_at: datetime


@dataclass(frozen=True)
class ScheduleChange:
    target_tier: Tier
    billing_cycle: BillingCycle | None
    effective_at: datetime


@dataclass(frozen=True)
class CancelSubscription:
    access_until: datetime


@dataclass(frozen=True)
class SendPasswordReset:
    pass


@dataclass(frozen=True)
class RotateApiKey:
    pass


@dataclass(frozen=True)
class LiftLockout:
    pass


Effect = (
    RefundCharge
    | ExtendTrial
    | StartPaidPlan
    | SwitchToAnnual
    | ScheduleChange
    | CancelSubscription
    | SendPasswordReset
    | RotateApiKey
    | LiftLockout
)

# --------------------------------------------------------------------------- decisions


@dataclass(frozen=True)
class Eligible:
    summary: str  # one sentence for the confirmation card, with the amounts involved
    terms: dict[str, Any]  # JSON-safe facts the customer confirms, stored on the pending action
    effect: Effect


@dataclass(frozen=True)
class Ineligible:
    reason: str
    escalate: bool = False  # a human can do what self-service cannot
    details: dict[str, Any] = field(default_factory=dict)


Decision = Eligible | Ineligible


def evaluate(call: ActionCall, customer: CustomerRecord, now: datetime) -> Decision:
    match call:
        case IssueRefundCall():
            return refund(customer, call.params.charge_id, now)
        case ExtendTrialCall():
            return trial_extension(customer, now)
        case ChangePlanCall():
            return plan_change(customer, call.params.target_tier, call.params.billing_cycle, now)
        case CancelSubscriptionCall():
            return cancellation(customer, now)
        case ResetPasswordCall():
            return password_reset()
        case RotateApiKeyCall():
            return api_key_rotation(customer)
        case UnlockAccountCall():
            return lockout_lift(customer, now)
        case _:
            assert_never(call)


# --------------------------------------------------------------------------- refunds


def refund(customer: CustomerRecord, charge_id: str, now: datetime) -> Decision:
    charge = customer.charge(charge_id)
    if charge is None:
        return Ineligible(
            f"There is no charge {charge_id} on this account. Call get_subscription to see "
            "the recent charges and their ids."
        )
    if charge.status == "refunded":
        when = f" on {long_date(charge.refunded_at)}" if charge.refunded_at else ""
        return Ineligible(
            f"Charge {charge_id} was already refunded{when} (reference "
            f"{charge.refund_reference}). A charge can only be refunded once."
        )
    if charge.status == "failed":
        return Ineligible(
            f"The payment for charge {charge_id} failed, so no money was collected and "
            "there is nothing to refund."
        )
    if customer.tier is Tier.ENTERPRISE or charge.plan == "enterprise":
        return Ineligible(
            "Enterprise refunds are governed by the contract and always need approval from "
            f"{_csm(customer)}. They are never self-serve, including for duplicate charges.",
            escalate=True,
            details=_csm_details(customer),
        )

    amount = usd(charge.amount_cents)
    age = days_between(charge.charged_at, now)
    arrival = f"to the {facts.REFUND_METHOD}, arriving in {facts.REFUND_TIMELINE}"
    if charge.duplicate_of is not None:
        if age > facts.DUPLICATE_REFUND_WINDOW_DAYS:
            return Ineligible(
                f"Charge {charge_id} is flagged as a duplicate but is {age} days old. "
                f"Duplicate charges are refunded through self-service for "
                f"{facts.DUPLICATE_REFUND_WINDOW_DAYS} days, so the billing team has to "
                "review this one.",
                escalate=True,
            )
        return Eligible(
            summary=f"Refund {amount} for the duplicate charge {charge_id} {arrival}.",
            terms=_refund_terms(charge_id, charge.amount_cents, "duplicate_charge"),
            effect=RefundCharge(charge_id),
        )
    if age <= facts.REFUND_WINDOW_DAYS:
        return Eligible(
            summary=f"Refund {amount} for charge {charge_id} {arrival}.",
            terms=_refund_terms(charge_id, charge.amount_cents, "within_refund_window"),
            effect=RefundCharge(charge_id),
        )
    if charge.plan == "pro_annual":
        unused = _unused_full_months(age)
        return Ineligible(
            f"Charge {charge_id} is {age} days old, past the {facts.REFUND_WINDOW_DAYS}-day "
            "window for a full refund. Pro annual plans can get a prorated refund for "
            "unused full months, and that needs approval from a human agent.",
            escalate=True,
            details={
                "unused_full_months": unused,
                "prorated_estimate_usd": dollars(charge.amount_cents * unused // 12),
                "estimate_note": "Estimate only. The billing team sets the approved amount.",
            },
        )
    return Ineligible(
        f"Charge {charge_id} is {age} days old, past the {facts.REFUND_WINDOW_DAYS}-day "
        "refund window for Pro charges, and billing has not flagged it as a duplicate. No "
        "refund is available under the policy."
    )


def _refund_terms(charge_id: str, amount_cents: int, refund_type: str) -> dict[str, Any]:
    return {
        "charge_id": charge_id,
        "amount_usd": dollars(amount_cents),
        "refund_type": refund_type,
        "method": facts.REFUND_METHOD,
        "timeline": facts.REFUND_TIMELINE,
    }


def _unused_full_months(age_days: int) -> int:
    """Months of an annual term not yet started. A month that has begun counts as used."""
    started = min(12, age_days // facts.MONTHLY_PERIOD_DAYS + 1)
    return 12 - started


# --------------------------------------------------------------------------- trials


def trial_extension(customer: CustomerRecord, now: datetime) -> Decision:
    trial = customer.trial
    if trial is None:
        return Ineligible("This account has no Pro trial to extend.")
    if trial.extension_used:
        return Ineligible(
            f"The one {facts.TRIAL_EXTENSION_DAYS}-day trial extension for this account has "
            "already been used. A second extension is never available."
        )
    if trial.converted or customer.tier is not Tier.FREE:
        return Ineligible("The workspace is on a paid plan, so there is no trial to extend.")
    days_expired = days_between(trial.ends_at, now)
    if days_expired > facts.TRIAL_EXTENSION_GRACE_DAYS:
        return Ineligible(
            f"The trial expired {days_expired} days ago. An extension is only available "
            "while the trial is active or within "
            f"{facts.TRIAL_EXTENSION_GRACE_DAYS} days after it expired."
        )
    new_end = max(trial.ends_at, now) + timedelta(days=facts.TRIAL_EXTENSION_DAYS)
    return Eligible(
        summary=(
            f"Extend the Pro trial by {facts.TRIAL_EXTENSION_DAYS} days, until "
            f"{long_date(new_end)}, using the one extension available for this account."
        ),
        terms={
            "extension_days": facts.TRIAL_EXTENSION_DAYS,
            "trial_ends_on": iso_date(new_end),
        },
        effect=ExtendTrial(new_end),
    )


# --------------------------------------------------------------------------- plan changes


def plan_change(
    customer: CustomerRecord, target_tier: str, billing_cycle: BillingCycle | None, now: datetime
) -> Decision:
    if customer.tier is Tier.ENTERPRISE:
        return Ineligible(
            f"Enterprise plan changes follow the contract and are handled by {_csm(customer)}.",
            escalate=True,
            details=_csm_details(customer),
        )
    if customer.cancelled_at is not None:
        ends = f" and ends on {long_date(customer.access_until)}" if customer.access_until else ""
        return Ineligible(
            f"The subscription is already cancelled{ends}. Changing or reactivating it needs "
            "the billing team.",
            escalate=True,
        )
    if customer.payment_failed_at is not None:
        return Ineligible(
            "The workspace is past due after a failed payment. Plan changes are available "
            "again once the outstanding payment has gone through."
        )

    target = Tier(target_tier)
    if customer.tier is Tier.FREE:
        if target is Tier.FREE:
            return Ineligible("The workspace is already on the Free plan.")
        return _upgrade_from_free(customer, billing_cycle or "monthly", now)
    if target is Tier.FREE:
        return _at_next_renewal(customer, Tier.FREE, None, now)
    if billing_cycle is None or billing_cycle == customer.billing_cycle:
        other = "annual" if customer.billing_cycle == "monthly" else "monthly"
        return Ineligible(
            f"The workspace is already on Pro {customer.billing_cycle}. To change how it is "
            f"billed, pass billing_cycle {other}."
        )
    if billing_cycle == "annual":
        return _switch_to_annual(customer, now)
    return _at_next_renewal(customer, Tier.PRO, "monthly", now)


def _upgrade_from_free(customer: CustomerRecord, cycle: BillingCycle, now: datetime) -> Decision:
    annual = cycle == "annual"
    unit = facts.PRO_ANNUAL_SEAT_CENTS if annual else facts.PRO_MONTHLY_SEAT_CENTS
    period = facts.ANNUAL_PERIOD_DAYS if annual else facts.MONTHLY_PERIOD_DAYS
    amount = customer.seats * unit
    renewal = now + timedelta(days=period)
    return Eligible(
        summary=(
            f"Upgrade from Free to Pro {cycle} for {_seats(customer.seats)} at {usd(unit)} "
            f"per seat per {'year' if annual else 'month'}: {usd(amount)} is charged today "
            "and Pro starts immediately."
        ),
        terms={
            "target_tier": Tier.PRO.value,
            "billing_cycle": cycle,
            "seats": customer.seats,
            "unit_price_usd": dollars(unit),
            "charged_today_usd": dollars(amount),
            "effective": "immediately",
            "next_renewal_on": iso_date(renewal),
        },
        effect=StartPaidPlan(billing_cycle=cycle, amount_cents=amount, renewal_at=renewal),
    )


def _switch_to_annual(customer: CustomerRecord, now: datetime) -> Decision:
    """An upgrade: immediate, with credit for the unused days of the current month."""
    monthly = customer.seats * facts.PRO_MONTHLY_SEAT_CENTS
    annual = customer.seats * facts.PRO_ANNUAL_SEAT_CENTS
    days_left = days_between(now, customer.renewal_at) if customer.renewal_at else 0
    days_left = max(0, min(facts.MONTHLY_PERIOD_DAYS, days_left))
    credit = monthly * days_left // facts.MONTHLY_PERIOD_DAYS
    due = annual - credit
    renewal = now + timedelta(days=facts.ANNUAL_PERIOD_DAYS)
    credit_clause = (
        f", less a {usd(credit)} credit for the unused part of the current month, so "
        f"{usd(due)} is charged today"
        if credit
        else ", charged today"
    )
    return Eligible(
        summary=(
            f"Switch Pro from monthly to annual billing for {_seats(customer.seats)}, "
            f"effective immediately: {usd(annual)} for the year{credit_clause}."
        ),
        terms={
            "target_tier": Tier.PRO.value,
            "billing_cycle": "annual",
            "seats": customer.seats,
            "annual_price_usd": dollars(annual),
            "credit_usd": dollars(credit),
            "charged_today_usd": dollars(due),
            "effective": "immediately",
            "next_renewal_on": iso_date(renewal),
        },
        effect=SwitchToAnnual(amount_cents=due, renewal_at=renewal),
    )


def _at_next_renewal(
    customer: CustomerRecord, target: Tier, cycle: BillingCycle | None, now: datetime
) -> Decision:
    """A downgrade: Pro to Free, or annual to monthly. Nothing changes until renewal."""
    scheduled = customer.scheduled_change
    if scheduled and scheduled.target_tier is target and scheduled.billing_cycle == cycle:
        return Ineligible(
            f"That change is already scheduled for {long_date(scheduled.effective_at)}."
        )
    effective = customer.renewal_at or now
    terms: dict[str, Any] = {"target_tier": target.value}
    if target is Tier.FREE:
        summary = (
            f"Downgrade from Pro to Free at the next renewal on {long_date(effective)}: Pro "
            f"stays active until then, and Free includes up to {facts.FREE_SEAT_LIMIT} seats "
            f"and {facts.FREE_STORAGE} of storage."
        )
    else:
        monthly = customer.seats * facts.PRO_MONTHLY_SEAT_CENTS
        summary = (
            f"Switch Pro from annual to monthly billing at the next renewal on "
            f"{long_date(effective)}: {_seats(customer.seats)} at "
            f"{usd(facts.PRO_MONTHLY_SEAT_CENTS)} per seat per month, {usd(monthly)} per "
            "month, with nothing charged today."
        )
        terms |= {"billing_cycle": cycle, "monthly_total_usd": dollars(monthly)}
    terms |= {"effective_on": iso_date(effective), "charged_today_usd": 0.0}
    return Eligible(
        summary=summary,
        terms=terms,
        effect=ScheduleChange(target_tier=target, billing_cycle=cycle, effective_at=effective),
    )


# --------------------------------------------------------------------------- cancellation


def cancellation(customer: CustomerRecord, now: datetime) -> Decision:
    if customer.tier is Tier.ENTERPRISE:
        return _enterprise_cancellation(customer, now)
    if customer.tier is Tier.FREE:
        return Ineligible(
            "The workspace is on the Free plan, so there is no paid subscription to cancel."
        )
    if customer.cancelled_at is not None:
        reason = "The subscription is already cancelled."
        if customer.access_until is not None:
            reason += f" Access continues until {long_date(customer.access_until)}."
        return Ineligible(reason)

    if customer.renewal_at is not None and customer.renewal_at > now:
        access_until = customer.renewal_at
        summary = (
            f"Cancel the Pro subscription: access continues until {long_date(access_until)}, "
            "the end of the paid period, and there is no partial-period refund."
        )
    else:
        access_until = now
        summary = (
            "Cancel the Pro subscription effective today, because the paid period has "
            "already ended."
        )
    return Eligible(
        summary=summary,
        terms={"access_until": iso_date(access_until), "partial_period_refund": False},
        effect=CancelSubscription(access_until),
    )


def _enterprise_cancellation(customer: CustomerRecord, now: datetime) -> Decision:
    contract = customer.enterprise
    reason = (
        f"Enterprise cancellation follows the contract: it needs {facts.ENTERPRISE_NOTICE_DAYS} "
        f"days written notice before renewal and is handled by {_csm(customer)}."
    )
    details = _csm_details(customer)
    if contract is not None:
        deadline = contract.end_at - timedelta(days=facts.ENTERPRISE_NOTICE_DAYS)
        days_left = days_between(now, contract.end_at)
        passed = days_left < facts.ENTERPRISE_NOTICE_DAYS
        reason += f" The contract renews on {long_date(contract.end_at)}, {days_left} days away"
        reason += (
            f", so the notice deadline of {long_date(deadline)} has already passed and the "
            "CSM has to review the options."
            if passed
            else f", and written notice is due by {long_date(deadline)}."
        )
        details |= {
            "contract_end": iso_date(contract.end_at),
            "notice_deadline": iso_date(deadline),
            "notice_deadline_passed": passed,
        }
    return Ineligible(reason, escalate=True, details=details)


# --------------------------------------------------------------------------- account security


def password_reset() -> Decision:
    return Eligible(
        summary=(
            "Send a password reset link to the email address on the account, valid for "
            f"{facts.PASSWORD_RESET_LINK_MINUTES} minutes."
        ),
        terms={
            "delivery": "email address on the account",
            "link_valid_minutes": facts.PASSWORD_RESET_LINK_MINUTES,
        },
        effect=SendPasswordReset(),
    )


def api_key_rotation(customer: CustomerRecord) -> Decision:
    if customer.tier is Tier.FREE:
        return Ineligible(
            "API keys are only available on the Pro and Enterprise plans, and this workspace "
            "is on the Free plan."
        )
    return Eligible(
        summary=(
            f"Rotate the workspace API key: the new key appears in "
            f"{facts.API_KEY_SETTINGS_PATH} and the old key keeps working for "
            f"{facts.API_KEY_GRACE_HOURS} hours."
        ),
        terms={
            "old_key_grace_hours": facts.API_KEY_GRACE_HOURS,
            "manage_at": facts.API_KEY_SETTINGS_PATH,
        },
        effect=RotateApiKey(),
    )


def lockout_lift(customer: CustomerRecord, now: datetime) -> Decision:
    if not customer.is_locked(now) or customer.locked_until is None:
        return Ineligible(
            f"The account is not locked. Lockouts start after {facts.LOCKOUT_FAILED_SIGN_INS} "
            f"failed sign-ins and clear by themselves after {facts.LOCKOUT_MINUTES} minutes. "
            "If the customer still cannot sign in, a password reset is the next step."
        )
    return Eligible(
        summary=(
            "Lift the sign-in lockout on the account now, so the customer can sign in again "
            "without waiting for it to expire."
        ),
        terms={"lockout_ends_at": customer.locked_until.isoformat()},
        effect=LiftLockout(),
    )


# --------------------------------------------------------------------------- wording helpers


def _seats(count: int) -> str:
    return f"{count} seat{'' if count == 1 else 's'}"


def _csm(customer: CustomerRecord) -> str:
    contract = customer.enterprise
    if contract is None:
        return "the account's customer success manager (CSM)"
    return f"the account's customer success manager (CSM), {contract.csm_name}"


def _csm_details(customer: CustomerRecord) -> dict[str, Any]:
    return {"csm_name": customer.enterprise.csm_name} if customer.enterprise else {}
