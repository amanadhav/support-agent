"""Read-only account tools: get_subscription and get_contract_status."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from app.contracts.domain import Tier
from app.contracts.interfaces import ToolContext, ToolResult

from . import facts
from .customer_context import refresh_customer
from .deps import ToolDeps
from .formatting import days_between, dollars, iso_date
from .inputs import CustomerLookupInput
from .policy import Eligible, trial_extension
from .records import Charge, CustomerRecord, EnterpriseContract, SlaIncident
from .results import ok

RECENT_CHARGES = 5


async def get_subscription(
    call: CustomerLookupInput, ctx: ToolContext, deps: ToolDeps
) -> ToolResult:
    record = deps.crm.require(call.customer_id)
    now = deps.crm.now()
    customer = refresh_customer(ctx.session, record, now, subscription=True)
    return ok(subscription_view(record, now), customer=customer)


async def get_contract_status(
    call: CustomerLookupInput, ctx: ToolContext, deps: ToolDeps
) -> ToolResult:
    record = deps.crm.require(call.customer_id)
    now = deps.crm.now()
    customer = refresh_customer(ctx.session, record, now, contract=True)
    return ok(contract_view(record, now), customer=customer)


# --------------------------------------------------------------------------- subscription


def subscription_view(record: CustomerRecord, now: datetime) -> dict[str, Any]:
    status = record.subscription_status(now)
    unit_price, price_basis = _price(record)
    view: dict[str, Any] = {
        "customer_id": record.customer_id,
        "tier": record.tier.value,
        "status": status,
        "seats": record.seats,
        "seat_limit": _seat_limit(record.tier),
        "billing_cycle": record.billing_cycle,
        "unit_price_usd": unit_price,
        "price_basis": price_basis,
        "renewal_date": (
            iso_date(record.renewal_at) if record.renewal_at and status != "cancelled" else None
        ),
        "auto_renew": record.auto_renew,
        "trial": _trial_view(record, now),
        "recent_charges": [
            _charge_view(charge)
            for charge in sorted(record.charges, key=lambda c: c.charged_at, reverse=True)[
                :RECENT_CHARGES
            ]
        ],
    }
    if record.payment_failed_at is not None:
        view["past_due"] = _past_due_view(record.payment_failed_at, now)
    if record.cancelled_at is not None:
        view["cancellation"] = {
            "cancelled_on": iso_date(record.cancelled_at),
            "access_until": iso_date(record.access_until) if record.access_until else None,
        }
    if record.scheduled_change is not None:
        change = record.scheduled_change
        view["scheduled_change"] = {
            "target_tier": change.target_tier.value,
            "billing_cycle": change.billing_cycle,
            "effective_on": iso_date(change.effective_at),
        }
    return view


def _price(record: CustomerRecord) -> tuple[float | None, str]:
    if record.tier is Tier.ENTERPRISE:
        return None, "custom annual contract"
    if record.tier is Tier.FREE:
        return 0.0, "free"
    if record.billing_cycle == "annual":
        return dollars(facts.PRO_ANNUAL_SEAT_CENTS), "per seat per year"
    return dollars(facts.PRO_MONTHLY_SEAT_CENTS), "per seat per month"


def _seat_limit(tier: Tier) -> int | None:
    """None means unlimited."""
    return {Tier.FREE: facts.FREE_SEAT_LIMIT, Tier.PRO: facts.PRO_SEAT_LIMIT}.get(tier)


def _trial_view(record: CustomerRecord, now: datetime) -> dict[str, Any]:
    trial = record.trial
    if trial is None:
        return {"status": "none"}
    return {
        "status": record.trial_status(now),
        "started_on": iso_date(trial.started_at),
        "ends_on": iso_date(trial.ends_at),
        "extension_used": trial.extension_used,
        # Asked of the policy engine so this flag and execute_action can never disagree.
        "extension_available": isinstance(trial_extension(record, now), Eligible),
    }


def _charge_view(charge: Charge) -> dict[str, Any]:
    view: dict[str, Any] = {
        "charge_id": charge.charge_id,
        "amount_usd": dollars(charge.amount_cents),
        "date": iso_date(charge.charged_at),
        "status": charge.status,
        "description": charge.description,
    }
    if charge.duplicate_of is not None:
        view["duplicate_of"] = charge.duplicate_of
    if charge.refunded_at is not None:
        view["refunded_on"] = iso_date(charge.refunded_at)
    return view


def _past_due_view(failed_at: datetime, now: datetime) -> dict[str, Any]:
    days = days_between(failed_at, now)
    if days >= facts.SUSPENDED_AFTER_DAYS:
        workspace = "suspended"
    elif days >= facts.READ_ONLY_AFTER_DAYS:
        workspace = "read_only"
    else:
        workspace = "full_access"
    return {
        "payment_failed_on": iso_date(failed_at),
        "days_past_due": days,
        "payment_retry_days": list(facts.PAYMENT_RETRY_DAYS),
        "retries_remaining": sum(1 for day in facts.PAYMENT_RETRY_DAYS if day > days),
        "workspace": workspace,
        "read_only_on": iso_date(failed_at + timedelta(days=facts.READ_ONLY_AFTER_DAYS)),
        "suspended_on": iso_date(failed_at + timedelta(days=facts.SUSPENDED_AFTER_DAYS)),
    }


# --------------------------------------------------------------------------- contract


def contract_view(record: CustomerRecord, now: datetime) -> dict[str, Any]:
    view: dict[str, Any] = {
        "customer_id": record.customer_id,
        "contract_type": "none",
        "status": record.contract_status(),
        "term_months": None,
        "start_date": None,
        "end_date": None,
        "auto_renew": record.auto_renew,
        "notice_period_days": 0,
        "in_renewal_window": False,
        "sla_tier": "none",
        "support": f"{facts.SUPPORT_CHANNELS[Tier.FREE]} only, no SLA",
    }
    if record.enterprise is not None:
        view |= _enterprise_terms(record.enterprise, now)
    elif record.tier is Tier.PRO:
        view |= _pro_terms(record)
    return view


def _pro_terms(record: CustomerRecord) -> dict[str, Any]:
    end = record.access_until if record.cancelled_at is not None else record.renewal_at
    return {
        "contract_type": record.billing_cycle,
        "term_months": 12 if record.billing_cycle == "annual" else 1,
        "start_date": iso_date(record.subscribed_at) if record.subscribed_at else None,
        "end_date": iso_date(end) if end else None,
        "sla_tier": "standard",
        "support": (
            f"{facts.SUPPORT_CHANNELS[Tier.PRO]}, first response within "
            f"{facts.FIRST_RESPONSE_TARGET[Tier.PRO]} ({facts.BUSINESS_HOURS})"
        ),
    }


def _enterprise_terms(contract: EnterpriseContract, now: datetime) -> dict[str, Any]:
    days_until_renewal = days_between(now, contract.end_at)
    notice_deadline = contract.end_at - timedelta(days=facts.ENTERPRISE_NOTICE_DAYS)
    return {
        "contract_type": "enterprise",
        "term_months": contract.term_months,
        "start_date": iso_date(contract.start_at),
        "end_date": iso_date(contract.end_at),
        "auto_renew": contract.auto_renew,
        "notice_period_days": facts.ENTERPRISE_NOTICE_DAYS,
        "days_until_renewal": days_until_renewal,
        "in_renewal_window": 0 <= days_until_renewal <= facts.ENTERPRISE_NOTICE_DAYS,
        "notice_deadline": iso_date(notice_deadline),
        "notice_deadline_passed": days_until_renewal < facts.ENTERPRISE_NOTICE_DAYS,
        "sla_tier": "enterprise",
        "uptime_sla_percent": facts.SLA_UPTIME_TARGET_PERCENT,
        "support": (
            f"{facts.SUPPORT_CHANNELS[Tier.ENTERPRISE]}, P1 first response within "
            f"{facts.FIRST_RESPONSE_TARGET[Tier.ENTERPRISE]}"
        ),
        "csm_name": contract.csm_name,
        "sla_incidents": [_incident_view(incident, now) for incident in contract.sla_incidents],
    }


def _incident_view(incident: SlaIncident, now: datetime) -> dict[str, Any]:
    deadline = incident.occurred_at + timedelta(days=facts.SLA_CREDIT_REQUEST_DAYS)
    return {
        "month": f"{incident.occurred_at:%Y-%m}",
        "incident_date": iso_date(incident.occurred_at),
        "uptime_percent": incident.uptime_percent,
        "credit_percent": facts.sla_credit_percent(incident.uptime_percent),
        "credit_request_deadline": iso_date(deadline),
        "credit_window_open": days_between(now, deadline) >= 0,
        "request_through": "the account CSM",
    }
