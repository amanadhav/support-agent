"""Demo customers for the mock CRM.

Every date is an offset from the `now` passed in, so "charged 3 days ago" stays true on
whatever day the server starts. Amounts follow the canonical price list in app.tools.facts.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.contracts.domain import Tier

from . import facts
from .records import Charge, CustomerRecord, EnterpriseContract, SlaIncident, Trial


def seed_customers(now: datetime) -> list[CustomerRecord]:
    return [_alice(now), _bob(now), _carol(now), _dan(now), _erin(now), _frank(now)]


def _days(count: int) -> timedelta:
    return timedelta(days=count)


def _last_day_of_previous_month(now: datetime) -> datetime:
    """Anchor for "last month", which a fixed offset in days cannot express."""
    return now.replace(day=1) - _days(1)


def _converted_trial(subscribed_at: datetime, *, extension_used: bool = False) -> Trial:
    """A trial that ended when the workspace started paying."""
    length = facts.TRIAL_DAYS + (facts.TRIAL_EXTENSION_DAYS if extension_used else 0)
    return Trial(
        started_at=subscribed_at - _days(length),
        ends_at=subscribed_at,
        extension_used=extension_used,
        converted=True,
    )


def _alice(now: datetime) -> CustomerRecord:
    contract_end = now + _days(150)
    return CustomerRecord(
        customer_id="cus_alice",
        email="alice@acme.example",
        name="Alice Chen",
        company="Acme Robotics",
        tier=Tier.ENTERPRISE,
        pin="7342",
        scenario=(
            "Enterprise on a 3-year contract with a dedicated CSM. Renews in about 5 months "
            "and had an SLA incident last month (99.2 percent uptime)."
        ),
        seats=240,
        billing_cycle="annual",
        subscribed_at=contract_end - _days(3 * 365),
        renewal_at=contract_end,
        auto_renew=True,
        enterprise=EnterpriseContract(
            start_at=contract_end - _days(3 * 365),
            end_at=contract_end,
            term_months=36,
            csm_name="Priya Raman",
            sla_incidents=[
                SlaIncident(occurred_at=_last_day_of_previous_month(now), uptime_percent=99.2)
            ],
        ),
        charges=[
            Charge(
                charge_id="ch_90412",
                amount_cents=8_640_000,
                charged_at=contract_end - _days(365),
                plan="enterprise",
                description="Enterprise annual invoice, contract year 3",
            )
        ],
        api_key_suffix="a91c",
    )


def _bob(now: datetime) -> CustomerRecord:
    seats = 12
    monthly = seats * facts.PRO_MONTHLY_SEAT_CENTS
    charged_at = now - _days(3)
    subscribed_at = charged_at - _days(9 * facts.MONTHLY_PERIOD_DAYS)
    description = f"Pro monthly, {seats} seats"
    return CustomerRecord(
        customer_id="cus_bob",
        email="bob@startup.example",
        name="Bob Tran",
        company="Launchpad Labs",
        tier=Tier.PRO,
        pin="9917",
        scenario=(
            "Pro monthly, 12 seats. Charged twice 3 days ago ($588.00 each): ch_80012 is the "
            "duplicate and can be refunded."
        ),
        seats=seats,
        billing_cycle="monthly",
        subscribed_at=subscribed_at,
        renewal_at=charged_at + _days(facts.MONTHLY_PERIOD_DAYS),
        auto_renew=True,
        trial=_converted_trial(subscribed_at),
        charges=[
            Charge(
                charge_id="ch_79644",
                amount_cents=monthly,
                charged_at=charged_at - _days(facts.MONTHLY_PERIOD_DAYS),
                plan="pro_monthly",
                description=description,
            ),
            Charge(
                charge_id="ch_80011",
                amount_cents=monthly,
                charged_at=charged_at,
                plan="pro_monthly",
                description=description,
            ),
            Charge(
                charge_id="ch_80012",
                amount_cents=monthly,
                charged_at=charged_at,
                plan="pro_monthly",
                description=f"{description} (duplicate of ch_80011)",
                duplicate_of="ch_80011",
            ),
        ],
        api_key_suffix="4be2",
    )


def _carol(now: datetime) -> CustomerRecord:
    trial_end = now - _days(6)
    return CustomerRecord(
        customer_id="cus_carol",
        email="carol@freelance.example",
        name="Carol Diaz",
        company=None,
        tier=Tier.FREE,
        pin="2288",
        scenario=(
            "Free plan. Her Pro trial expired 6 days ago and the one 7-day extension is "
            "still available."
        ),
        seats=1,
        trial=Trial(started_at=trial_end - _days(facts.TRIAL_DAYS), ends_at=trial_end),
    )


def _dan(now: datetime) -> CustomerRecord:
    seats = 5
    monthly = seats * facts.PRO_MONTHLY_SEAT_CENTS
    failed_at = now - _days(9)
    subscribed_at = failed_at - _days(7 * facts.MONTHLY_PERIOD_DAYS)
    return CustomerRecord(
        customer_id="cus_dan",
        email="dan@pastdue.example",
        name="Dan Okafor",
        company="Okafor Design",
        tier=Tier.PRO,
        pin="6105",
        scenario=(
            "Pro monthly, 5 seats. Payment failed 9 days ago, so the workspace is past due. "
            "His trial extension was already used."
        ),
        seats=seats,
        billing_cycle="monthly",
        subscribed_at=subscribed_at,
        renewal_at=failed_at,
        auto_renew=True,
        trial=_converted_trial(subscribed_at, extension_used=True),
        payment_failed_at=failed_at,
        charges=[
            Charge(
                charge_id="ch_61203",
                amount_cents=monthly,
                charged_at=failed_at - _days(facts.MONTHLY_PERIOD_DAYS),
                plan="pro_monthly",
                description=f"Pro monthly, {seats} seats",
            ),
            Charge(
                charge_id="ch_61877",
                amount_cents=monthly,
                charged_at=failed_at,
                plan="pro_monthly",
                description=f"Pro monthly, {seats} seats (payment failed)",
                status="failed",
            ),
        ],
        api_key_suffix="d07e",
    )


def _erin(now: datetime) -> CustomerRecord:
    contract_end = now + _days(60)
    contract_start = contract_end - _days(365)
    return CustomerRecord(
        customer_id="cus_erin",
        email="erin@globex.example",
        name="Erin Walsh",
        company="Globex",
        tier=Tier.ENTERPRISE,
        pin="5560",
        scenario=(
            "Enterprise. The contract renews in 60 days, inside the 90-day notice window, "
            "and she wants to cancel."
        ),
        seats=85,
        billing_cycle="annual",
        subscribed_at=contract_start,
        renewal_at=contract_end,
        auto_renew=True,
        enterprise=EnterpriseContract(
            start_at=contract_start,
            end_at=contract_end,
            term_months=12,
            csm_name="Marcus Webb",
        ),
        charges=[
            Charge(
                charge_id="ch_88130",
                amount_cents=4_080_000,
                charged_at=contract_start,
                plan="enterprise",
                description="Enterprise annual invoice",
            )
        ],
        api_key_suffix="c3f8",
    )


def _frank(now: datetime) -> CustomerRecord:
    seats = 8
    charged_at = now - _days(45)
    return CustomerRecord(
        customer_id="cus_frank",
        email="frank@studio.example",
        name="Frank Li",
        company="Studio Li",
        tier=Tier.PRO,
        pin="3331",
        scenario=(
            "Pro annual, 8 seats. Charged $3,920.00 45 days ago (ch_70455), outside the "
            "30-day refund window."
        ),
        seats=seats,
        billing_cycle="annual",
        subscribed_at=charged_at,
        renewal_at=charged_at + _days(facts.ANNUAL_PERIOD_DAYS),
        auto_renew=True,
        trial=_converted_trial(charged_at),
        charges=[
            Charge(
                charge_id="ch_70455",
                amount_cents=seats * facts.PRO_ANNUAL_SEAT_CENTS,
                charged_at=charged_at,
                plan="pro_annual",
                description=f"Pro annual, {seats} seats",
            )
        ],
        api_key_suffix="19ab",
    )
