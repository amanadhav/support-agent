"""In-memory mock CRM and billing system.

It stands in for the upstream systems a real support agent would call. Customers are seeded
relative to an injectable clock so the demo scenarios never go stale, and state changes only
through the methods below. Eligibility rules do not live here: the CRM stores facts and
applies changes, app.tools.policy decides what is allowed.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from datetime import datetime, timedelta

from app.contracts.api import DemoAccount
from app.contracts.domain import Ticket, Tier
from app.core.clock import utc_now

from . import facts
from .records import (
    BillingCycle,
    Charge,
    CustomerRecord,
    Priority,
    ScheduledChange,
    TicketRecord,
    Trial,
)
from .seed import seed_customers

Clock = Callable[[], datetime]
Seed = Callable[[datetime], list[CustomerRecord]]


class CrmError(Exception):
    """A change was requested that the stored state cannot take. Always a caller bug."""


class MockCrm:
    def __init__(
        self,
        clock: Clock = utc_now,
        *,
        seed: Seed | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._clock = clock
        self._seed = seed or seed_customers
        self._rng = rng or random.Random()
        self._customers: dict[str, CustomerRecord] = {}
        self._by_email: dict[str, str] = {}
        self._tickets: list[TicketRecord] = []
        self._issued_ids: set[str] = set()
        self.reset()

    # ------------------------------------------------------------------ lifecycle and reads

    def reset(self) -> None:
        """Drop every change and re-seed the demo customers relative to the clock's now."""
        records = self._seed(self._clock())
        self._customers = {record.customer_id: record for record in records}
        self._by_email = {_normalise_email(r.email): r.customer_id for r in records}
        self._tickets = []
        self._issued_ids = {c.charge_id for r in records for c in r.charges}

    def now(self) -> datetime:
        return self._clock()

    def get(self, customer_id: str) -> CustomerRecord | None:
        return self._customers.get(customer_id)

    def require(self, customer_id: str) -> CustomerRecord:
        """get() for callers that already established the customer exists."""
        record = self._customers.get(customer_id)
        if record is None:
            raise CrmError(f"unknown customer {customer_id}")
        return record

    def find_by_email(self, email: str) -> CustomerRecord | None:
        customer_id = self._by_email.get(_normalise_email(email))
        return self._customers.get(customer_id) if customer_id else None

    def customers(self) -> list[CustomerRecord]:
        return list(self._customers.values())

    def tickets(self) -> list[TicketRecord]:
        return list(self._tickets)

    def demo_accounts(self) -> list[DemoAccount]:
        """The seeded scenarios for the account picker, unaffected by changes made since."""
        return [
            DemoAccount(
                email=record.email,
                name=record.name,
                tier=record.tier.value,
                pin_hint=record.pin[-2:],
                scenario=record.scenario,
            )
            for record in self._seed(self._clock())
        ]

    # ------------------------------------------------------------------ changes

    def refund_charge(self, customer_id: str, charge_id: str) -> Charge:
        charge = self.require(customer_id).charge(charge_id)
        if charge is None or charge.status != "paid":
            raise CrmError(f"charge {charge_id} cannot be refunded")
        charge.status = "refunded"
        charge.refunded_at = self.now()
        charge.refund_reference = self.new_reference("RF")
        return charge

    def extend_trial(self, customer_id: str, new_end: datetime) -> Trial:
        trial = self.require(customer_id).trial
        if trial is None or trial.extension_used or trial.converted:
            raise CrmError(f"trial of {customer_id} cannot be extended")
        trial.ends_at = new_end
        trial.extension_used = True
        return trial

    def start_paid_plan(
        self, customer_id: str, billing_cycle: BillingCycle, amount_cents: int, renewal_at: datetime
    ) -> Charge:
        """Move a Free workspace to Pro right away and bill the first period."""
        record = self.require(customer_id)
        if record.tier is not Tier.FREE:
            raise CrmError(f"{customer_id} is already on a paid plan")
        record.tier = Tier.PRO
        record.subscribed_at = self.now()
        if record.trial is not None:
            record.trial.converted = True
        return self._bill_period(record, billing_cycle, amount_cents, renewal_at)

    def switch_to_annual(self, customer_id: str, amount_cents: int, renewal_at: datetime) -> Charge:
        record = self.require(customer_id)
        if record.tier is not Tier.PRO or record.billing_cycle != "monthly":
            raise CrmError(f"{customer_id} is not on Pro monthly")
        record.scheduled_change = None
        return self._bill_period(record, "annual", amount_cents, renewal_at)

    def schedule_change(self, customer_id: str, change: ScheduledChange) -> None:
        self.require(customer_id).scheduled_change = change

    def cancel_subscription(self, customer_id: str, access_until: datetime) -> None:
        record = self.require(customer_id)
        record.cancelled_at = self.now()
        record.access_until = access_until
        record.auto_renew = False
        record.scheduled_change = None

    def send_password_reset(self, customer_id: str) -> None:
        self.require(customer_id).password_reset_sent_at = self.now()

    def rotate_api_key(self, customer_id: str) -> tuple[str, datetime]:
        """Issue a new key. Returns its last four characters and when the old key stops."""
        record = self.require(customer_id)
        record.api_key_suffix = f"{self._rng.getrandbits(16):04x}"
        record.previous_api_key_valid_until = self.now() + timedelta(
            hours=facts.API_KEY_GRACE_HOURS
        )
        return record.api_key_suffix, record.previous_api_key_valid_until

    def lift_lockout(self, customer_id: str) -> None:
        record = self.require(customer_id)
        record.locked_until = None
        record.failed_sign_ins = 0

    def simulate_lockout(self, customer_id: str) -> datetime:
        """Put the account in the state five failed sign-ins leave it in. Demo and test hook."""
        record = self.require(customer_id)
        record.failed_sign_ins = facts.LOCKOUT_FAILED_SIGN_INS
        record.locked_until = self.now() + timedelta(minutes=facts.LOCKOUT_MINUTES)
        return record.locked_until

    def open_ticket(
        self, *, reason: str, summary: str, priority: Priority, queue: str, customer_id: str | None
    ) -> Ticket:
        ticket = Ticket(
            ticket_id=self._unique_id("NIM-"),
            reason=reason,
            summary=summary,
            priority=priority,
            queue=queue,
            created_at=self.now(),
        )
        self._tickets.append(TicketRecord(ticket=ticket, customer_id=customer_id))
        return ticket

    def new_reference(self, prefix: str) -> str:
        """A receipt reference such as RF-48213."""
        return self._unique_id(f"{prefix}-")

    # ------------------------------------------------------------------ internals

    def _bill_period(
        self,
        record: CustomerRecord,
        billing_cycle: BillingCycle,
        amount_cents: int,
        renewal_at: datetime,
    ) -> Charge:
        record.billing_cycle = billing_cycle
        record.renewal_at = renewal_at
        record.auto_renew = True
        seats = f"{record.seats} seat{'' if record.seats == 1 else 's'}"
        charge = Charge(
            charge_id=self._unique_id("ch_"),
            amount_cents=amount_cents,
            charged_at=self.now(),
            plan="pro_annual" if billing_cycle == "annual" else "pro_monthly",
            description=f"Pro {billing_cycle}, {seats}",
        )
        record.charges.append(charge)
        return charge

    def _unique_id(self, prefix: str) -> str:
        while True:
            candidate = f"{prefix}{self._rng.randint(10_000, 99_999)}"
            if candidate not in self._issued_ids:
                self._issued_ids.add(candidate)
                return candidate


def _normalise_email(email: str) -> str:
    return email.strip().casefold()
