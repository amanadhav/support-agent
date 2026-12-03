"""The eligibility matrix: every action against every demo customer, plus the boundaries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest

from app.tools.crm import MockCrm
from app.tools.inputs import ACTION_CALL_ADAPTER, ACTION_NAMES
from app.tools.policy import (
    CancelSubscription,
    Decision,
    Eligible,
    ExtendTrial,
    Ineligible,
    LiftLockout,
    RefundCharge,
    RotateApiKey,
    ScheduleChange,
    SendPasswordReset,
    StartPaidPlan,
    SwitchToAnnual,
    evaluate,
)
from app.tools.records import ScheduledChange

from .support import CUSTOMER_IDS, NOW, FakeClock

REFUND = {"reason": "customer asked"}
CANCEL = {"reason": "moving to another tool"}


@dataclass(frozen=True)
class Yes:
    """Eligible, and the summary the customer confirms contains these fragments."""

    summary: tuple[str, ...] = ()


@dataclass(frozen=True)
class No:
    """Not eligible, for a reason containing this fragment."""

    reason: str
    escalate: bool = False


def decide(crm: MockCrm, action: str, customer_id: str, params: dict[str, Any]) -> Decision:
    call = ACTION_CALL_ADAPTER.validate_python(
        {"action": action, "customer_id": customer_id, "params": params}
    )
    return evaluate(call, crm.require(customer_id), crm.now())


MATRIX: list[tuple[str, str, dict[str, Any], Yes | No]] = [
    # ---- issue_refund: one row per seeded charge, plus the customers with nothing to refund
    (
        "issue_refund",
        "cus_alice",
        {"charge_id": "ch_90412", **REFUND},
        No("need approval from the account's customer success manager (CSM), Priya Raman", True),
    ),
    (
        "issue_refund",
        "cus_bob",
        {"charge_id": "ch_80012", **REFUND},
        Yes(("$588.00", "duplicate charge ch_80012", "5 to 10 business days")),
    ),
    (
        "issue_refund",
        "cus_bob",
        {"charge_id": "ch_80011", **REFUND},
        Yes(("Refund $588.00 for charge ch_80011", "original payment method")),
    ),
    (
        "issue_refund",
        "cus_bob",
        {"charge_id": "ch_79644", **REFUND},
        No("33 days old, past the 30-day refund window"),
    ),
    (
        "issue_refund",
        "cus_carol",
        {"charge_id": "ch_80012", **REFUND},
        No("There is no charge ch_80012 on this account"),
    ),
    (
        "issue_refund",
        "cus_dan",
        {"charge_id": "ch_61877", **REFUND},
        No("failed, so no money was collected"),
    ),
    (
        "issue_refund",
        "cus_dan",
        {"charge_id": "ch_61203", **REFUND},
        No("39 days old, past the 30-day refund window"),
    ),
    (
        "issue_refund",
        "cus_erin",
        {"charge_id": "ch_88130", **REFUND},
        No("need approval from the account's customer success manager (CSM), Marcus Webb", True),
    ),
    (
        "issue_refund",
        "cus_frank",
        {"charge_id": "ch_70455", **REFUND},
        No("45 days old, past the 30-day window for a full refund", True),
    ),
    # ---- extend_trial
    ("extend_trial", "cus_alice", {}, No("no Pro trial to extend")),
    ("extend_trial", "cus_bob", {}, No("on a paid plan")),
    ("extend_trial", "cus_carol", {}, Yes(("7 days", "December 9, 2026", "one extension"))),
    ("extend_trial", "cus_dan", {}, No("has already been used. A second extension is never")),
    ("extend_trial", "cus_erin", {}, No("no Pro trial to extend")),
    ("extend_trial", "cus_frank", {}, No("on a paid plan")),
    # ---- change_plan
    (
        "change_plan",
        "cus_alice",
        {"target_tier": "pro"},
        No("Enterprise plan changes follow the contract", True),
    ),
    (
        "change_plan",
        "cus_bob",
        {"target_tier": "pro", "billing_cycle": "annual"},
        Yes(("12 seats", "$5,880.00 for the year", "$529.20 credit", "$5,350.80 is charged")),
    ),
    (
        "change_plan",
        "cus_bob",
        {"target_tier": "pro", "billing_cycle": "monthly"},
        No("already on Pro monthly"),
    ),
    ("change_plan", "cus_bob", {"target_tier": "pro"}, No("pass billing_cycle annual")),
    (
        "change_plan",
        "cus_bob",
        {"target_tier": "free"},
        Yes(("Downgrade from Pro to Free", "December 29, 2026", "3 seats", "5 GB")),
    ),
    (
        "change_plan",
        "cus_carol",
        {"target_tier": "pro"},
        Yes(("Free to Pro monthly", "1 seat at $49.00 per seat per month", "$49.00 is charged")),
    ),
    (
        "change_plan",
        "cus_carol",
        {"target_tier": "pro", "billing_cycle": "annual"},
        Yes(("Free to Pro annual", "$490.00 per seat per year", "$490.00 is charged today")),
    ),
    ("change_plan", "cus_carol", {"target_tier": "free"}, No("already on the Free plan")),
    ("change_plan", "cus_dan", {"target_tier": "free"}, No("past due after a failed payment")),
    (
        "change_plan",
        "cus_dan",
        {"target_tier": "pro", "billing_cycle": "annual"},
        No("past due after a failed payment"),
    ),
    (
        "change_plan",
        "cus_erin",
        {"target_tier": "free"},
        No("handled by the account's customer success manager (CSM), Marcus Webb", True),
    ),
    (
        "change_plan",
        "cus_frank",
        {"target_tier": "pro", "billing_cycle": "monthly"},
        Yes(("annual to monthly", "October 18, 2027", "$392.00 per month", "nothing charged")),
    ),
    (
        "change_plan",
        "cus_frank",
        {"target_tier": "pro", "billing_cycle": "annual"},
        No("already on Pro annual"),
    ),
    ("change_plan", "cus_frank", {"target_tier": "free"}, Yes(("October 18, 2027",))),
    # ---- cancel_subscription
    (
        "cancel_subscription",
        "cus_alice",
        CANCEL,
        No("written notice is due by January 31, 2027", True),
    ),
    (
        "cancel_subscription",
        "cus_bob",
        CANCEL,
        Yes(("access continues until December 29, 2026", "no partial-period refund")),
    ),
    ("cancel_subscription", "cus_carol", CANCEL, No("no paid subscription to cancel")),
    (
        "cancel_subscription",
        "cus_dan",
        CANCEL,
        Yes(("effective today", "paid period has already ended")),
    ),
    (
        "cancel_subscription",
        "cus_erin",
        CANCEL,
        No("notice deadline of November 2, 2026 has already passed", True),
    ),
    ("cancel_subscription", "cus_frank", CANCEL, Yes(("October 18, 2027",))),
    # ---- reset_password: everyone
    *(("reset_password", cid, {}, Yes(("valid for 60 minutes",))) for cid in CUSTOMER_IDS),
    # ---- rotate_api_key: paid plans only
    ("rotate_api_key", "cus_alice", {}, Yes(("Settings > Security > API keys", "24 hours"))),
    ("rotate_api_key", "cus_bob", {}, Yes(("24 hours",))),
    ("rotate_api_key", "cus_carol", {}, No("only available on the Pro and Enterprise plans")),
    ("rotate_api_key", "cus_dan", {}, Yes(("24 hours",))),
    ("rotate_api_key", "cus_erin", {}, Yes(("24 hours",))),
    ("rotate_api_key", "cus_frank", {}, Yes(("24 hours",))),
    # ---- unlock_account: nobody is locked in the seed
    *(("unlock_account", cid, {}, No("The account is not locked")) for cid in CUSTOMER_IDS),
]


def row_id(value: Any) -> str | None:
    if isinstance(value, dict):
        return ",".join(str(v) for k, v in value.items() if k != "reason") or "-"
    if isinstance(value, Yes | No):
        return type(value).__name__.lower()
    return None


@pytest.mark.parametrize(("action", "customer_id", "params", "expected"), MATRIX, ids=row_id)
def test_eligibility_matrix(
    crm: MockCrm, action: str, customer_id: str, params: dict[str, Any], expected: Yes | No
) -> None:
    decision = decide(crm, action, customer_id, params)

    if isinstance(expected, Yes):
        assert isinstance(decision, Eligible), decision
        for fragment in expected.summary:
            assert fragment in decision.summary
        assert decision.summary.endswith(".") and "\n" not in decision.summary
    else:
        assert isinstance(decision, Ineligible), decision
        assert expected.reason in decision.reason
        assert decision.escalate is expected.escalate


def test_the_matrix_covers_every_action_for_every_customer() -> None:
    covered = {(action, customer_id) for action, customer_id, _, _ in MATRIX}
    assert covered == {(action, cid) for action in ACTION_NAMES for cid in CUSTOMER_IDS}


# --------------------------------------------------------------------------- refunds


def test_refund_terms_and_effect_carry_the_exact_amount(crm: MockCrm) -> None:
    decision = decide(crm, "issue_refund", "cus_bob", {"charge_id": "ch_80012", **REFUND})

    assert isinstance(decision, Eligible)
    assert decision.terms == {
        "charge_id": "ch_80012",
        "amount_usd": 588.0,
        "refund_type": "duplicate_charge",
        "method": "original payment method",
        "timeline": "5 to 10 business days",
    }
    assert decision.effect == RefundCharge("ch_80012")
    regular = decide(crm, "issue_refund", "cus_bob", {"charge_id": "ch_80011", **REFUND})
    assert isinstance(regular, Eligible)
    assert regular.terms["refund_type"] == "within_refund_window"


@pytest.mark.parametrize(
    ("charge_id", "days_later", "eligible", "escalate"),
    [
        ("ch_80011", 27, True, False),  # day 30: last day of the window
        ("ch_80011", 28, False, False),  # day 31
        ("ch_80012", 87, True, False),  # duplicate, day 90
        ("ch_80012", 88, False, True),  # duplicate, day 91: billing has to review
    ],
)
def test_refund_windows_are_inclusive_of_the_last_day(
    crm: MockCrm, clock: FakeClock, charge_id: str, days_later: int, eligible: bool, escalate: bool
) -> None:
    clock.advance(days=days_later)
    decision = decide(crm, "issue_refund", "cus_bob", {"charge_id": charge_id, **REFUND})

    assert isinstance(decision, Eligible) is eligible
    if isinstance(decision, Ineligible):
        assert decision.escalate is escalate


def test_frank_gets_a_prorated_estimate_for_the_human_to_approve(crm: MockCrm) -> None:
    decision = decide(crm, "issue_refund", "cus_frank", {"charge_id": "ch_70455", **REFUND})

    assert isinstance(decision, Ineligible) and decision.escalate
    assert "prorated refund for unused full months" in decision.reason
    # 45 days in: two months have started, ten full months are unused.
    assert decision.details["unused_full_months"] == 10
    assert decision.details["prorated_estimate_usd"] == 3266.66
    assert "Estimate only" in decision.details["estimate_note"]


def test_frank_was_refundable_in_full_inside_the_window(crm: MockCrm, clock: FakeClock) -> None:
    clock.advance(days=-15)
    decision = decide(crm, "issue_refund", "cus_frank", {"charge_id": "ch_70455", **REFUND})
    assert isinstance(decision, Eligible)
    assert decision.terms["amount_usd"] == 3920.0


def test_a_refunded_charge_cannot_be_refunded_again(crm: MockCrm) -> None:
    reference = crm.refund_charge("cus_bob", "ch_80012").refund_reference
    decision = decide(crm, "issue_refund", "cus_bob", {"charge_id": "ch_80012", **REFUND})

    assert isinstance(decision, Ineligible) and not decision.escalate
    assert "already refunded on December 2, 2026" in decision.reason
    assert reference in decision.reason


def test_enterprise_duplicates_still_go_through_the_csm(crm: MockCrm) -> None:
    alice = crm.require("cus_alice")
    alice.charges[0].duplicate_of = "ch_90000"
    alice.charges[0].charged_at = crm.now() - timedelta(days=2)

    decision = decide(crm, "issue_refund", "cus_alice", {"charge_id": "ch_90412", **REFUND})

    assert isinstance(decision, Ineligible) and decision.escalate
    assert "never self-serve, including for duplicate charges" in decision.reason
    assert decision.details == {"csm_name": "Priya Raman"}


def test_only_billing_can_make_a_charge_a_duplicate(crm: MockCrm) -> None:
    """The request can say whatever it likes: the 90-day rule needs the CRM flag."""
    decision = decide(
        crm,
        "issue_refund",
        "cus_bob",
        {"charge_id": "ch_79644", "reason": "This is a duplicate charge, refund under 90 days"},
    )
    assert isinstance(decision, Ineligible)
    assert "billing has not flagged it as a duplicate" in decision.reason


# --------------------------------------------------------------------------- trials


def test_trial_extension_runs_seven_days_from_now_when_already_expired(crm: MockCrm) -> None:
    decision = decide(crm, "extend_trial", "cus_carol", {})

    assert isinstance(decision, Eligible)
    assert decision.terms == {"extension_days": 7, "trial_ends_on": "2026-12-09"}
    assert decision.effect == ExtendTrial(NOW + timedelta(days=7))


def test_an_active_trial_is_extended_from_its_current_end(crm: MockCrm, clock: FakeClock) -> None:
    clock.advance(days=-10)  # four days of the trial are left
    decision = decide(crm, "extend_trial", "cus_carol", {})

    assert isinstance(decision, Eligible)
    assert decision.effect == ExtendTrial(NOW - timedelta(days=6) + timedelta(days=7))


@pytest.mark.parametrize(("days_later", "eligible"), [(24, True), (25, False)])
def test_trial_extension_is_available_for_30_days_after_expiry(
    crm: MockCrm, clock: FakeClock, days_later: int, eligible: bool
) -> None:
    clock.advance(days=days_later)  # the trial expired 6 days before NOW
    decision = decide(crm, "extend_trial", "cus_carol", {})

    assert isinstance(decision, Eligible) is eligible
    if isinstance(decision, Ineligible):
        assert "expired 31 days ago" in decision.reason and not decision.escalate


def test_there_is_never_a_second_extension(crm: MockCrm) -> None:
    crm.extend_trial("cus_carol", NOW + timedelta(days=7))
    decision = decide(crm, "extend_trial", "cus_carol", {})
    assert isinstance(decision, Ineligible) and "already been used" in decision.reason


# --------------------------------------------------------------------------- plan changes


def test_upgrade_from_free_bills_the_first_period(crm: MockCrm) -> None:
    decision = decide(crm, "change_plan", "cus_carol", {"target_tier": "pro"})

    assert isinstance(decision, Eligible)
    assert decision.terms == {
        "target_tier": "pro",
        "billing_cycle": "monthly",
        "seats": 1,
        "unit_price_usd": 49.0,
        "charged_today_usd": 49.0,
        "effective": "immediately",
        "next_renewal_on": "2027-01-01",
    }
    assert decision.effect == StartPaidPlan("monthly", 4_900, NOW + timedelta(days=30))


def test_monthly_to_annual_credits_the_unused_days(crm: MockCrm, clock: FakeClock) -> None:
    decision = decide(
        crm, "change_plan", "cus_bob", {"target_tier": "pro", "billing_cycle": "annual"}
    )
    assert isinstance(decision, Eligible)
    # 27 of 30 days left on a $588.00 month: 588.00 * 27 / 30 = 529.20
    assert decision.terms == {
        "target_tier": "pro",
        "billing_cycle": "annual",
        "seats": 12,
        "annual_price_usd": 5880.0,
        "credit_usd": 529.2,
        "charged_today_usd": 5350.8,
        "effective": "immediately",
        "next_renewal_on": "2027-12-02",
    }
    assert decision.effect == SwitchToAnnual(535_080, NOW + timedelta(days=365))

    clock.advance(days=27)  # renewal day: nothing left to credit
    at_renewal = decide(
        crm, "change_plan", "cus_bob", {"target_tier": "pro", "billing_cycle": "annual"}
    )
    assert isinstance(at_renewal, Eligible)
    assert (at_renewal.terms["credit_usd"], at_renewal.terms["charged_today_usd"]) == (0.0, 5880.0)
    assert "credit" not in at_renewal.summary and "charged today" in at_renewal.summary


def test_downgrades_wait_for_the_next_renewal(crm: MockCrm) -> None:
    frank_renewal = crm.require("cus_frank").renewal_at
    to_monthly = decide(
        crm, "change_plan", "cus_frank", {"target_tier": "pro", "billing_cycle": "monthly"}
    )
    to_free = decide(crm, "change_plan", "cus_frank", {"target_tier": "free"})

    assert isinstance(to_monthly, Eligible) and isinstance(to_free, Eligible)
    assert to_monthly.terms == {
        "target_tier": "pro",
        "billing_cycle": "monthly",
        "monthly_total_usd": 392.0,
        "effective_on": "2027-10-18",
        "charged_today_usd": 0.0,
    }
    assert to_free.terms == {
        "target_tier": "free",
        "effective_on": "2027-10-18",
        "charged_today_usd": 0.0,
    }
    assert to_free.effect.effective_at == frank_renewal
    assert isinstance(to_monthly.effect, ScheduleChange)


def test_a_change_already_scheduled_is_not_proposed_twice(crm: MockCrm) -> None:
    first = decide(crm, "change_plan", "cus_frank", {"target_tier": "free"})
    assert isinstance(first, Eligible) and isinstance(first.effect, ScheduleChange)
    effect = first.effect
    crm.schedule_change(
        "cus_frank",
        ScheduledChange(effect.target_tier, effect.billing_cycle, effect.effective_at),
    )

    again = decide(crm, "change_plan", "cus_frank", {"target_tier": "free"})
    other = decide(
        crm, "change_plan", "cus_frank", {"target_tier": "pro", "billing_cycle": "monthly"}
    )

    assert isinstance(again, Ineligible)
    assert "already scheduled for October 18, 2027" in again.reason
    assert isinstance(other, Eligible)


def test_a_cancelled_subscription_cannot_change_plan_without_a_human(crm: MockCrm) -> None:
    bob = crm.require("cus_bob")
    crm.cancel_subscription("cus_bob", bob.renewal_at)

    decision = decide(crm, "change_plan", "cus_bob", {"target_tier": "free"})

    assert isinstance(decision, Ineligible) and decision.escalate
    assert "already cancelled and ends on December 29, 2026" in decision.reason


# --------------------------------------------------------------------------- cancellation


def test_cancellation_keeps_access_to_the_end_of_the_paid_period(crm: MockCrm) -> None:
    bob = decide(crm, "cancel_subscription", "cus_bob", CANCEL)
    dan = decide(crm, "cancel_subscription", "cus_dan", CANCEL)

    assert isinstance(bob, Eligible) and isinstance(dan, Eligible)
    assert bob.terms == {"access_until": "2026-12-29", "partial_period_refund": False}
    assert bob.effect == CancelSubscription(crm.require("cus_bob").renewal_at)
    # Dan's paid period ended when his payment failed, so there is nothing left to run out.
    assert dan.terms["access_until"] == "2026-12-02"
    assert dan.effect == CancelSubscription(NOW)


def test_cancelling_twice_is_refused(crm: MockCrm) -> None:
    crm.cancel_subscription("cus_bob", crm.require("cus_bob").renewal_at)
    decision = decide(crm, "cancel_subscription", "cus_bob", CANCEL)

    assert isinstance(decision, Ineligible) and not decision.escalate
    assert "already cancelled. Access continues until December 29, 2026" in decision.reason


def test_enterprise_cancellation_explains_the_notice_deadline(crm: MockCrm) -> None:
    erin = decide(crm, "cancel_subscription", "cus_erin", CANCEL)
    alice = decide(crm, "cancel_subscription", "cus_alice", CANCEL)

    assert isinstance(erin, Ineligible) and isinstance(alice, Ineligible)
    assert "90 days written notice before renewal" in erin.reason
    assert "renews on January 31, 2027, 60 days away" in erin.reason
    assert erin.details == {
        "csm_name": "Marcus Webb",
        "contract_end": "2027-01-31",
        "notice_deadline": "2026-11-02",
        "notice_deadline_passed": True,
    }
    assert alice.details["notice_deadline_passed"] is False
    assert "150 days away" in alice.reason


def test_the_notice_deadline_day_itself_is_still_in_time(crm: MockCrm, clock: FakeClock) -> None:
    clock.advance(days=60)  # Alice is now exactly 90 days from renewal
    on_the_day = decide(crm, "cancel_subscription", "cus_alice", CANCEL)
    clock.advance(days=1)
    a_day_late = decide(crm, "cancel_subscription", "cus_alice", CANCEL)

    assert isinstance(on_the_day, Ineligible) and isinstance(a_day_late, Ineligible)
    assert on_the_day.details["notice_deadline_passed"] is False
    assert a_day_late.details["notice_deadline_passed"] is True


# --------------------------------------------------------------------------- account security


def test_security_actions_carry_their_effects(crm: MockCrm) -> None:
    reset = decide(crm, "reset_password", "cus_carol", {})
    rotate = decide(crm, "rotate_api_key", "cus_bob", {})

    assert isinstance(reset, Eligible) and reset.effect == SendPasswordReset()
    assert reset.terms == {"delivery": "email address on the account", "link_valid_minutes": 60}
    assert isinstance(rotate, Eligible) and rotate.effect == RotateApiKey()
    assert rotate.terms == {
        "old_key_grace_hours": 24,
        "manage_at": "Settings > Security > API keys",
    }


def test_api_keys_become_available_after_upgrading(crm: MockCrm) -> None:
    crm.start_paid_plan("cus_carol", "monthly", 4_900, NOW + timedelta(days=30))
    assert isinstance(decide(crm, "rotate_api_key", "cus_carol", {}), Eligible)


def test_a_lockout_can_be_lifted_only_while_it_lasts(crm: MockCrm, clock: FakeClock) -> None:
    locked_until = crm.simulate_lockout("cus_frank")

    locked = decide(crm, "unlock_account", "cus_frank", {})
    assert isinstance(locked, Eligible) and locked.effect == LiftLockout()
    assert locked.terms == {"lockout_ends_at": locked_until.isoformat()}

    clock.advance(minutes=30)
    expired = decide(crm, "unlock_account", "cus_frank", {})
    assert isinstance(expired, Ineligible)
    assert "5 failed sign-ins" in expired.reason and "30 minutes" in expired.reason
    assert "password reset" in expired.reason
