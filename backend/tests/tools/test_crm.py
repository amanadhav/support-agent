"""The mock CRM: seed data that never goes stale, mutable state per instance, reset."""

from __future__ import annotations

import random
import re
from datetime import UTC, datetime, timedelta

import pytest

from app.contracts.api import DemoAccount
from app.contracts.domain import Tier
from app.tools import facts
from app.tools.crm import CrmError, MockCrm
from app.tools.formatting import days_between
from app.tools.records import ScheduledChange

from .support import CUSTOMER_IDS, EMAILS, NOW, PINS, FakeClock


def test_seed_holds_the_six_demo_customers(crm: MockCrm) -> None:
    by_id = {record.customer_id: record for record in crm.customers()}
    assert tuple(by_id) == CUSTOMER_IDS
    assert {cid: record.email for cid, record in by_id.items()} == EMAILS
    assert {cid: record.pin[-2:] for cid, record in by_id.items()} == PINS
    assert all(re.fullmatch(r"[0-9]{4}", record.pin) for record in by_id.values())
    assert {cid: record.tier for cid, record in by_id.items()} == {
        "cus_alice": Tier.ENTERPRISE,
        "cus_bob": Tier.PRO,
        "cus_carol": Tier.FREE,
        "cus_dan": Tier.PRO,
        "cus_erin": Tier.ENTERPRISE,
        "cus_frank": Tier.PRO,
    }
    assert (by_id["cus_alice"].name, by_id["cus_alice"].company) == ("Alice Chen", "Acme Robotics")
    assert (by_id["cus_bob"].name, by_id["cus_bob"].company) == ("Bob Tran", "Launchpad Labs")
    assert (by_id["cus_carol"].name, by_id["cus_carol"].company) == ("Carol Diaz", None)
    assert (by_id["cus_dan"].name, by_id["cus_dan"].company) == ("Dan Okafor", "Okafor Design")
    assert (by_id["cus_erin"].name, by_id["cus_erin"].company) == ("Erin Walsh", "Globex")
    assert (by_id["cus_frank"].name, by_id["cus_frank"].company) == ("Frank Li", "Studio Li")


def assert_scenarios_hold(crm: MockCrm, now: datetime) -> None:
    """Every fact the demo scenarios promise, expressed relative to now."""
    alice = crm.require("cus_alice")
    assert alice.enterprise is not None
    assert alice.enterprise.csm_name == "Priya Raman"
    assert alice.enterprise.term_months == 36
    assert days_between(now, alice.enterprise.end_at) == 150
    assert alice.enterprise.end_at - alice.enterprise.start_at == timedelta(days=3 * 365)
    (incident,) = alice.enterprise.sla_incidents
    assert incident.uptime_percent == 99.2
    last_month = now.replace(day=1) - timedelta(days=1)
    assert (incident.occurred_at.year, incident.occurred_at.month) == (
        last_month.year,
        last_month.month,
    )

    bob = crm.require("cus_bob")
    assert (bob.billing_cycle, bob.seats) == ("monthly", 12)
    original, duplicate = bob.charge("ch_80011"), bob.charge("ch_80012")
    assert original is not None and duplicate is not None
    assert original.amount_cents == duplicate.amount_cents == 58_800
    assert original.amount_cents == bob.seats * facts.PRO_MONTHLY_SEAT_CENTS
    assert days_between(original.charged_at, now) == days_between(duplicate.charged_at, now) == 3
    assert (original.duplicate_of, duplicate.duplicate_of) == (None, "ch_80011")

    carol = crm.require("cus_carol")
    assert carol.trial is not None and not carol.trial.extension_used
    assert days_between(carol.trial.ends_at, now) == 6
    assert carol.trial.ends_at - carol.trial.started_at == timedelta(days=facts.TRIAL_DAYS)
    assert carol.subscription_status(now) == "trial_expired"
    assert carol.charges == []

    dan = crm.require("cus_dan")
    assert (dan.billing_cycle, dan.seats) == ("monthly", 5)
    assert dan.payment_failed_at is not None and days_between(dan.payment_failed_at, now) == 9
    assert dan.subscription_status(now) == "past_due"
    assert dan.trial is not None and dan.trial.extension_used

    erin = crm.require("cus_erin")
    assert erin.enterprise is not None
    assert days_between(now, erin.enterprise.end_at) == 60
    assert days_between(now, erin.enterprise.end_at) < facts.ENTERPRISE_NOTICE_DAYS

    frank = crm.require("cus_frank")
    assert (frank.billing_cycle, frank.seats) == ("annual", 8)
    charge = frank.charge("ch_70455")
    assert charge is not None and charge.amount_cents == 392_000
    assert charge.amount_cents == frank.seats * facts.PRO_ANNUAL_SEAT_CENTS
    assert days_between(charge.charged_at, now) == 45


@pytest.mark.parametrize(
    "now",
    [
        NOW,
        datetime(2027, 1, 1, 0, 0, tzinfo=UTC),  # year boundary
        datetime(2028, 2, 29, 23, 59, tzinfo=UTC),  # leap day
        datetime(2031, 3, 31, 8, 30, tzinfo=UTC),  # no 31st in the previous month
    ],
    ids=lambda moment: moment.date().isoformat(),
)
def test_scenarios_are_relative_to_the_clock_so_they_never_go_stale(now: datetime) -> None:
    assert_scenarios_hold(MockCrm(FakeClock(now)), now)


def test_email_lookup_ignores_case_and_surrounding_whitespace(crm: MockCrm) -> None:
    assert crm.find_by_email("  BOB@Startup.Example ") is crm.require("cus_bob")
    assert crm.find_by_email("nobody@startup.example") is None
    assert crm.find_by_email("") is None


def test_pin_check_compares_only_the_last_two_digits(crm: MockCrm) -> None:
    alice = crm.require("cus_alice")
    assert alice.pin_matches("42")
    assert not alice.pin_matches("73")
    assert not alice.pin_matches("7342")


def test_refund_marks_the_charge_and_cannot_happen_twice(crm: MockCrm, clock: FakeClock) -> None:
    charge = crm.refund_charge("cus_bob", "ch_80012")
    assert charge.status == "refunded"
    assert charge.refunded_at == clock.now
    assert charge.refund_reference is not None
    assert re.fullmatch(r"RF-[0-9]{5}", charge.refund_reference)
    assert crm.require("cus_bob").charge("ch_80011").status == "paid"
    with pytest.raises(CrmError):
        crm.refund_charge("cus_bob", "ch_80012")
    with pytest.raises(CrmError):
        crm.refund_charge("cus_dan", "ch_61877")  # a failed payment collected nothing


def test_trial_extension_is_recorded_and_single_use(crm: MockCrm, clock: FakeClock) -> None:
    new_end = clock.now + timedelta(days=7)
    trial = crm.extend_trial("cus_carol", new_end)
    assert trial.extension_used and trial.ends_at == new_end
    assert crm.require("cus_carol").subscription_status(clock.now) == "trialing"
    with pytest.raises(CrmError):
        crm.extend_trial("cus_carol", new_end + timedelta(days=7))


def test_expired_trial_reads_as_plain_free_once_the_grace_period_is_over(
    crm: MockCrm, clock: FakeClock
) -> None:
    carol = crm.require("cus_carol")
    clock.advance(days=facts.TRIAL_EXTENSION_GRACE_DAYS - 6)
    assert carol.subscription_status(clock.now) == "trial_expired"
    clock.advance(days=1)
    assert carol.subscription_status(clock.now) == "active"


def test_cancelled_plan_shows_its_end_date_and_stops_renewing(
    crm: MockCrm, clock: FakeClock
) -> None:
    bob = crm.require("cus_bob")
    bob.scheduled_change = ScheduledChange(Tier.FREE, None, bob.renewal_at)
    crm.cancel_subscription("cus_bob", bob.renewal_at)
    assert bob.subscription_status(clock.now) == "cancelled"
    assert bob.contract_status() == "cancelled"
    assert bob.access_until == bob.renewal_at
    assert (bob.cancelled_at, bob.auto_renew, bob.scheduled_change) == (clock.now, False, None)


def test_plan_changes_bill_a_new_period(crm: MockCrm, clock: FakeClock) -> None:
    renewal = clock.now + timedelta(days=30)
    charge = crm.start_paid_plan("cus_carol", "monthly", 4_900, renewal)
    carol = crm.require("cus_carol")
    assert (carol.tier, carol.billing_cycle, carol.renewal_at) == (Tier.PRO, "monthly", renewal)
    assert carol.trial is not None and carol.trial.converted
    assert carol.subscription_status(clock.now) == "active"
    assert (charge.amount_cents, charge.plan, charge.status) == (4_900, "pro_monthly", "paid")
    assert charge.description == "Pro monthly, 1 seat"
    assert carol.charge(charge.charge_id) is charge
    with pytest.raises(CrmError):
        crm.start_paid_plan("cus_carol", "monthly", 4_900, renewal)

    annual = crm.switch_to_annual("cus_bob", 535_080, clock.now + timedelta(days=365))
    assert crm.require("cus_bob").billing_cycle == "annual"
    assert (annual.plan, annual.description) == ("pro_annual", "Pro annual, 12 seats")
    with pytest.raises(CrmError):
        crm.switch_to_annual("cus_frank", 1, clock.now)


def test_api_key_rotation_keeps_the_old_key_for_24_hours(crm: MockCrm, clock: FakeClock) -> None:
    before = crm.require("cus_bob").api_key_suffix
    suffix, old_key_until = crm.rotate_api_key("cus_bob")
    assert suffix != before and re.fullmatch(r"[0-9a-f]{4}", suffix)
    assert old_key_until == clock.now + timedelta(hours=24)
    assert crm.require("cus_bob").api_key_suffix == suffix


def test_lockout_lasts_30_minutes_and_can_be_lifted(crm: MockCrm, clock: FakeClock) -> None:
    frank = crm.require("cus_frank")
    assert not frank.is_locked(clock.now)
    assert crm.simulate_lockout("cus_frank") == clock.now + timedelta(minutes=30)
    assert frank.is_locked(clock.now) and frank.failed_sign_ins == 5
    clock.advance(minutes=30)
    assert not frank.is_locked(clock.now)

    crm.simulate_lockout("cus_frank")
    crm.lift_lockout("cus_frank")
    assert not frank.is_locked(clock.now) and frank.failed_sign_ins == 0


def test_tickets_get_unique_nim_ids(crm: MockCrm, clock: FakeClock) -> None:
    tickets = [
        crm.open_ticket(
            reason="r", summary="s", priority="normal", queue="tier2", customer_id="cus_bob"
        )
        for _ in range(200)
    ]
    ids = {ticket.ticket_id for ticket in tickets}
    assert len(ids) == 200
    assert all(re.fullmatch(r"NIM-[0-9]{5}", ticket_id) for ticket_id in ids)
    assert tickets[0].created_at == clock.now
    assert [record.customer_id for record in crm.tickets()] == ["cus_bob"] * 200


def test_changes_to_unknown_customers_are_rejected(crm: MockCrm) -> None:
    assert crm.get("cus_nobody") is None
    with pytest.raises(CrmError):
        crm.require("cus_nobody")
    with pytest.raises(CrmError):
        crm.send_password_reset("cus_nobody")


def test_reset_restores_the_seed_and_reseeds_from_the_current_time(
    crm: MockCrm, clock: FakeClock
) -> None:
    crm.refund_charge("cus_bob", "ch_80012")
    crm.cancel_subscription("cus_frank", clock.now)
    crm.simulate_lockout("cus_dan")
    crm.open_ticket(reason="r", summary="s", priority="low", queue="tier2", customer_id=None)
    clock.advance(days=400)

    crm.reset()

    assert crm.require("cus_bob").charge("ch_80012").status == "paid"
    assert crm.require("cus_frank").cancelled_at is None
    assert crm.require("cus_dan").locked_until is None
    assert crm.tickets() == []
    assert_scenarios_hold(crm, clock.now)


def test_state_is_per_instance() -> None:
    first, second = MockCrm(FakeClock()), MockCrm(FakeClock())
    first.refund_charge("cus_bob", "ch_80012")
    assert second.require("cus_bob").charge("ch_80012").status == "paid"


def test_demo_accounts_describe_the_seeded_scenarios(crm: MockCrm) -> None:
    accounts = crm.demo_accounts()
    assert all(isinstance(account, DemoAccount) for account in accounts)
    assert [account.email for account in accounts] == list(EMAILS.values())
    assert [account.pin_hint for account in accounts] == list(PINS.values())
    assert [account.tier for account in accounts] == [
        "enterprise",
        "pro",
        "free",
        "pro",
        "enterprise",
        "pro",
    ]
    assert [account.name for account in accounts][:2] == ["Alice Chen", "Bob Tran"]
    for account in accounts:
        assert 20 < len(account.scenario) < 200
        assert "\n" not in account.scenario
    by_email = {account.email: account.scenario for account in accounts}
    assert "ch_80012" in by_email["bob@startup.example"]
    assert "$588.00" in by_email["bob@startup.example"]
    assert "$3,920.00" in by_email["frank@studio.example"]
    assert "60 days" in by_email["erin@globex.example"]
    assert "99.2 percent" in by_email["alice@acme.example"]


def test_demo_accounts_ignore_changes_made_during_the_demo(crm: MockCrm, clock: FakeClock) -> None:
    before = crm.demo_accounts()
    crm.start_paid_plan("cus_carol", "monthly", 4_900, clock.now + timedelta(days=30))
    assert crm.demo_accounts() == before


def test_seeded_randomness_makes_ids_reproducible() -> None:
    first = MockCrm(FakeClock(), rng=random.Random(3)).new_reference("RF")
    second = MockCrm(FakeClock(), rng=random.Random(3)).new_reference("RF")
    assert first == second
