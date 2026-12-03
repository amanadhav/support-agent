"""Records held by the mock CRM.

Plain mutable dataclasses. They store facts and answer simple questions about themselves.
Changes go through MockCrm, and eligibility rules live in app.tools.policy.
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from app.contracts.domain import Ticket, Tier

from . import facts

BillingCycle = Literal["monthly", "annual"]
ChargePlan = Literal["pro_monthly", "pro_annual", "enterprise"]
ChargeStatus = Literal["paid", "failed", "refunded"]
SubscriptionStatus = Literal["active", "trialing", "trial_expired", "past_due", "cancelled"]
ContractStatus = Literal["none", "active", "past_due", "cancelled"]
TrialStatus = Literal["none", "active", "expired", "converted"]
Priority = Literal["low", "normal", "high", "urgent"]


@dataclass
class Charge:
    charge_id: str
    amount_cents: int
    charged_at: datetime
    plan: ChargePlan
    description: str
    status: ChargeStatus = "paid"
    duplicate_of: str | None = None  # set by billing when it detects a double charge
    refunded_at: datetime | None = None
    refund_reference: str | None = None


@dataclass
class Trial:
    started_at: datetime
    ends_at: datetime
    extension_used: bool = False
    converted: bool = False  # the workspace moved to a paid plan


@dataclass
class SlaIncident:
    occurred_at: datetime
    uptime_percent: float  # measured uptime for the month of the incident


@dataclass
class EnterpriseContract:
    start_at: datetime
    end_at: datetime
    term_months: int
    csm_name: str
    auto_renew: bool = True
    sla_incidents: list[SlaIncident] = field(default_factory=list)


@dataclass
class ScheduledChange:
    """A downgrade that takes effect at the next renewal."""

    target_tier: Tier
    billing_cycle: BillingCycle | None
    effective_at: datetime


@dataclass
class CustomerRecord:
    customer_id: str
    email: str
    name: str
    company: str | None
    tier: Tier
    pin: str  # 4 digits. Support only ever asks for the last two.
    scenario: str  # one line for the demo account picker
    seats: int
    billing_cycle: BillingCycle | None = None
    subscribed_at: datetime | None = None  # start of the current paid plan
    renewal_at: datetime | None = None  # end of the current paid period
    auto_renew: bool = False
    trial: Trial | None = None
    charges: list[Charge] = field(default_factory=list)
    payment_failed_at: datetime | None = None
    cancelled_at: datetime | None = None
    access_until: datetime | None = None
    scheduled_change: ScheduledChange | None = None
    enterprise: EnterpriseContract | None = None
    api_key_suffix: str | None = None
    previous_api_key_valid_until: datetime | None = None
    failed_sign_ins: int = 0
    locked_until: datetime | None = None
    password_reset_sent_at: datetime | None = None

    def charge(self, charge_id: str) -> Charge | None:
        return next((c for c in self.charges if c.charge_id == charge_id), None)

    def pin_matches(self, last_two: str) -> bool:
        return hmac.compare_digest(self.pin[-2:].encode(), last_two.encode())

    def is_locked(self, now: datetime) -> bool:
        return self.locked_until is not None and self.locked_until > now

    def trial_status(self, now: datetime) -> TrialStatus:
        if self.trial is None:
            return "none"
        if self.trial.converted:
            return "converted"
        return "active" if now < self.trial.ends_at else "expired"

    def subscription_status(self, now: datetime) -> SubscriptionStatus:
        if self.cancelled_at is not None:
            return "cancelled"
        if self.payment_failed_at is not None:
            return "past_due"
        if self.tier is Tier.FREE and self.trial is not None and not self.trial.converted:
            if now < self.trial.ends_at:
                return "trialing"
            grace = timedelta(days=facts.TRIAL_EXTENSION_GRACE_DAYS)
            if now - self.trial.ends_at <= grace:
                return "trial_expired"
        return "active"

    def contract_status(self) -> ContractStatus:
        if self.tier is Tier.FREE:
            return "none"
        if self.cancelled_at is not None:
            return "cancelled"
        if self.payment_failed_at is not None:
            return "past_due"
        return "active"


@dataclass(frozen=True)
class TicketRecord:
    """A ticket as the human queue sees it: the contract Ticket plus who it is about."""

    ticket: Ticket
    customer_id: str | None
