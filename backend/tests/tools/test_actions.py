"""execute_action through the registry: propose, confirm in a later turn, then change the CRM."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from typing import Any

import pytest

from app.contracts.domain import PendingAction, Tier
from app.contracts.interfaces import ActionOutcome, ToolResult
from app.tools import cancel_pending

from .support import NOW, Harness, make_harness

REFUND = {"charge_id": "ch_80012", "reason": "charged twice"}


async def bob(h: Harness) -> Harness:
    await h.verify("cus_bob", pin=True)
    return h


def refunded(h: Harness, charge_id: str = "ch_80012") -> bool:
    return h.crm.require("cus_bob").charge(charge_id).status == "refunded"


# --------------------------------------------------------------------------- proposal


async def test_first_call_proposes_and_changes_nothing(h: Harness) -> None:
    await bob(h)
    h.turn = 4

    result = await h.act("issue_refund", "cus_bob", REFUND)

    assert result.status == "needs_confirmation"
    assert result.error is None and result.action_outcome is None
    pending = h.session.pending_action
    assert isinstance(pending, PendingAction)
    assert result.proposed_action == pending
    assert re.fullmatch(r"act_[0-9a-f]{16}", pending.action_id)
    assert pending.action == "issue_refund"
    assert pending.summary == (
        "Refund $588.00 for the duplicate charge ch_80012 to the original payment method, "
        "arriving in 5 to 10 business days."
    )
    assert pending.params == {
        "customer_id": "cus_bob",
        "charge_id": "ch_80012",
        "amount_usd": 588.0,
        "refund_type": "duplicate_charge",
        "method": "original payment method",
        "timeline": "5 to 10 business days",
        "reason": "charged twice",
    }
    assert pending.proposed_turn == 4
    assert pending.created_at == NOW
    assert pending.expires_at == NOW + timedelta(minutes=10)
    assert result.data["needs_confirmation"] is True
    assert result.data["action_id"] == pending.action_id
    assert result.data["summary"] == pending.summary
    assert "Nothing has been done yet" in result.data["next_step"]
    assert not refunded(h)
    assert h.progress.messages[-1] == "Checking refund eligibility"


async def test_a_repeat_in_the_same_turn_is_denied(h: Harness) -> None:
    await bob(h)
    proposal = await h.act("issue_refund", "cus_bob", REFUND)

    for _ in range(3):
        repeat = await h.act("issue_refund", "cus_bob", REFUND)
        assert repeat.status == "denied"
        assert repeat.error.code == "CONFIRMATION_REQUIRED"
        assert repeat.data["action_id"] == proposal.data["action_id"]
        assert repeat.action_outcome is None and repeat.proposed_action is None

    assert h.session.pending_action == proposal.proposed_action
    assert not refunded(h)


async def test_an_earlier_turn_index_never_executes(h: Harness) -> None:
    await bob(h)
    h.turn = 5
    await h.act("issue_refund", "cus_bob", REFUND)
    h.turn = 3

    result = await h.act("issue_refund", "cus_bob", REFUND)

    assert result.error.code == "CONFIRMATION_REQUIRED" and not refunded(h)


# --------------------------------------------------------------------------- execution


async def test_a_later_turn_executes_and_returns_a_receipt(h: Harness) -> None:
    await bob(h)
    await h.call("get_subscription", {"customer_id": "cus_bob"})
    proposal = await h.act("issue_refund", "cus_bob", REFUND)
    h.next_turn()
    h.progress.events.clear()

    result = await h.act("issue_refund", "cus_bob", REFUND)

    assert result.status == "ok" and result.error is None
    outcome = result.action_outcome
    assert isinstance(outcome, ActionOutcome)
    assert (outcome.action_id, outcome.action, outcome.status) == (
        proposal.data["action_id"],
        "issue_refund",
        "executed",
    )
    assert re.fullmatch(r"RF-[0-9]{5}", outcome.receipt["reference"])
    assert outcome.receipt == {
        "reference": outcome.receipt["reference"],
        "charge_id": "ch_80012",
        "amount_usd": 588.0,
        "method": "original payment method",
        "timeline": "5 to 10 business days",
    }
    assert "Refund of $588.00" in outcome.message
    assert result.data == {
        "executed": True,
        "action_id": outcome.action_id,
        "action": "issue_refund",
        "message": outcome.message,
        "receipt": outcome.receipt,
    }
    assert json.loads(result.to_model_content())["receipt"]["amount_usd"] == 588.0
    # Applied once, pending cleared, and the CRM remembers the receipt reference.
    assert h.session.pending_action is None and result.proposed_action is None
    charge = h.crm.require("cus_bob").charge("ch_80012")
    assert (charge.status, charge.refund_reference) == ("refunded", outcome.receipt["reference"])
    assert not refunded(h, "ch_80011")
    assert h.progress.messages == ["Checking refund eligibility", "Issuing the refund"]


async def test_the_reason_wording_is_not_part_of_the_match(h: Harness) -> None:
    await bob(h)
    await h.act("issue_refund", "cus_bob", REFUND)
    h.next_turn()

    result = await h.act(
        "issue_refund", "cus_bob", {"charge_id": "ch_80012", "reason": "customer said yes"}
    )

    assert result.status == "ok" and refunded(h)


async def test_executing_twice_is_impossible(h: Harness) -> None:
    await bob(h)
    await h.act("issue_refund", "cus_bob", REFUND)
    h.next_turn()
    await h.act("issue_refund", "cus_bob", REFUND)
    h.next_turn()

    again = await h.act("issue_refund", "cus_bob", REFUND)

    assert again.status == "denied" and again.error.code == "NOT_ELIGIBLE"
    assert "already refunded" in again.error.message
    assert again.action_outcome is None and h.session.pending_action is None


async def test_confirming_on_the_card_executes_by_action_id(h: Harness) -> None:
    await bob(h)
    proposal = await h.act("issue_refund", "cus_bob", REFUND)
    action_id = proposal.data["action_id"]

    # The turn index did not move, the explicit confirmation is what authorises it.
    result = await h.act("issue_refund", "cus_bob", REFUND, confirmed_action_id=action_id)

    assert result.status == "ok" and refunded(h)
    assert result.action_outcome.action_id == action_id


async def test_a_confirmation_for_another_action_id_does_not_count(h: Harness) -> None:
    await bob(h)
    await h.act("issue_refund", "cus_bob", REFUND)

    result = await h.act("issue_refund", "cus_bob", REFUND, confirmed_action_id="act_other")

    assert result.error.code == "CONFIRMATION_REQUIRED" and not refunded(h)


async def test_a_card_confirmation_does_not_cover_different_params(h: Harness) -> None:
    await bob(h)
    proposal = await h.act("issue_refund", "cus_bob", REFUND)
    h.next_turn()

    switched = await h.act(
        "issue_refund",
        "cus_bob",
        {"charge_id": "ch_80011", "reason": "the other one"},
        confirmed_action_id=proposal.data["action_id"],
    )

    # The customer confirmed ch_80012. A call for ch_80011 is a new proposal, not an execution.
    assert switched.status == "needs_confirmation"
    assert not refunded(h, "ch_80011") and not refunded(h, "ch_80012")


# --------------------------------------------------------------------------- re-proposal


async def test_different_params_replace_the_pending_action(h: Harness) -> None:
    await bob(h)
    first = await h.act("issue_refund", "cus_bob", REFUND)
    h.next_turn()

    second = await h.act(
        "issue_refund", "cus_bob", {"charge_id": "ch_80011", "reason": "actually this one"}
    )

    assert second.status == "needs_confirmation"
    assert second.data["action_id"] != first.data["action_id"]
    assert second.data["replaced_action_id"] == first.data["action_id"]
    assert h.session.pending_action == second.proposed_action
    assert h.session.pending_action.params["charge_id"] == "ch_80011"
    assert h.session.pending_action.proposed_turn == h.turn
    assert not refunded(h, "ch_80011") and not refunded(h, "ch_80012")

    # The replaced proposal is gone: going back to it starts over as well.
    back = await h.act("issue_refund", "cus_bob", REFUND)
    assert back.status == "needs_confirmation" and not refunded(h)


async def test_a_different_action_replaces_the_pending_action(h: Harness) -> None:
    await bob(h)
    refund = await h.act("issue_refund", "cus_bob", REFUND)
    h.next_turn()

    cancel = await h.act("cancel_subscription", "cus_bob", {"reason": "too expensive"})

    assert cancel.status == "needs_confirmation"
    assert cancel.data["replaced_action_id"] == refund.data["action_id"]
    assert h.session.pending_action.action == "cancel_subscription"
    assert h.crm.require("cus_bob").cancelled_at is None and not refunded(h)


async def test_an_ineligible_request_leaves_the_pending_action_alone(h: Harness) -> None:
    await bob(h)
    proposal = await h.act("issue_refund", "cus_bob", REFUND)

    other = await h.act("issue_refund", "cus_bob", {"charge_id": "ch_79644", "reason": "old"})

    assert other.status == "denied" and other.error.code == "NOT_ELIGIBLE"
    assert other.action_outcome is None
    assert h.session.pending_action == proposal.proposed_action


async def test_omitting_an_optional_param_matches_its_default(h: Harness) -> None:
    await h.verify("cus_carol", pin=True)
    await h.act("change_plan", "cus_carol", {"target_tier": "pro"})
    h.next_turn()

    result = await h.act(
        "change_plan", "cus_carol", {"target_tier": "pro", "billing_cycle": "monthly"}
    )

    assert result.status == "ok"
    assert h.crm.require("cus_carol").billing_cycle == "monthly"


async def test_a_different_billing_cycle_is_a_new_proposal(h: Harness) -> None:
    await h.verify("cus_carol", pin=True)
    await h.act("change_plan", "cus_carol", {"target_tier": "pro"})
    h.next_turn()

    result = await h.act(
        "change_plan", "cus_carol", {"target_tier": "pro", "billing_cycle": "annual"}
    )

    assert result.status == "needs_confirmation"
    assert "$490.00 is charged today" in result.data["summary"]
    assert h.crm.require("cus_carol").tier is Tier.FREE


# --------------------------------------------------------------------------- expiry and cancel


async def test_an_expired_proposal_is_reported_and_cleared(h: Harness) -> None:
    await bob(h)
    proposal = await h.act("issue_refund", "cus_bob", REFUND)
    h.next_turn()
    h.clock.advance(minutes=10)

    result = await h.act("issue_refund", "cus_bob", REFUND)

    assert result.status == "denied"
    assert result.error.code == "CONFIRMATION_EXPIRED"
    assert result.action_outcome == ActionOutcome(
        action_id=proposal.data["action_id"],
        action="issue_refund",
        status="expired",
        message="The confirmation window closed before the customer confirmed. Nothing was done.",
    )
    assert h.session.pending_action is None and not refunded(h)

    # Asking again starts a fresh proposal with a fresh window.
    again = await h.act("issue_refund", "cus_bob", REFUND)
    assert again.status == "needs_confirmation"
    assert again.data["action_id"] != proposal.data["action_id"]
    assert again.proposed_action.expires_at == h.clock.now + timedelta(minutes=10)


async def test_the_last_second_of_the_window_still_counts(h: Harness) -> None:
    await bob(h)
    await h.act("issue_refund", "cus_bob", REFUND)
    h.next_turn()
    h.clock.advance(minutes=9, seconds=59)

    assert (await h.act("issue_refund", "cus_bob", REFUND)).status == "ok"


async def test_a_card_confirmation_cannot_revive_an_expired_proposal(h: Harness) -> None:
    await bob(h)
    proposal = await h.act("issue_refund", "cus_bob", REFUND)
    h.clock.advance(minutes=11)

    result = await h.act(
        "issue_refund", "cus_bob", REFUND, confirmed_action_id=proposal.data["action_id"]
    )

    assert result.error.code == "CONFIRMATION_EXPIRED" and not refunded(h)


async def test_the_confirmation_window_is_configurable() -> None:
    h = await bob(make_harness(confirmation_ttl_s=30))
    proposal = await h.act("issue_refund", "cus_bob", REFUND)
    assert proposal.proposed_action.expires_at == NOW + timedelta(seconds=30)


async def test_cancel_pending_drops_the_proposal(h: Harness) -> None:
    await bob(h)
    proposal = await h.act("issue_refund", "cus_bob", REFUND)

    outcome = h.registry.cancel_pending(h.session)

    assert outcome == ActionOutcome(
        action_id=proposal.data["action_id"],
        action="issue_refund",
        status="cancelled",
        message="Cancelled at the customer's request. Nothing was changed.",
    )
    assert h.session.pending_action is None
    assert h.registry.cancel_pending(h.session) is None
    assert cancel_pending(h.session) is None

    # A declined action does not execute later: the next call is a new proposal.
    h.next_turn()
    later = await h.act("issue_refund", "cus_bob", REFUND)
    assert later.status == "needs_confirmation" and not refunded(h)


# --------------------------------------------------------------------------- rechecks at commit


async def test_eligibility_is_checked_again_at_confirmation(h: Harness) -> None:
    await bob(h)
    proposal = await h.act("issue_refund", "cus_bob", REFUND)
    h.next_turn()
    # Another conversation with Bob's team gets the same charge refunded first.
    other = await bob(h.other_session())
    await other.act("issue_refund", "cus_bob", REFUND)
    other.next_turn()
    assert (await other.act("issue_refund", "cus_bob", REFUND)).status == "ok"

    result = await h.act("issue_refund", "cus_bob", REFUND)

    assert result.status == "denied" and result.error.code == "NOT_ELIGIBLE"
    assert result.action_outcome.status == "failed"
    assert result.action_outcome.action_id == proposal.data["action_id"]
    assert "already refunded" in result.action_outcome.message
    assert h.session.pending_action is None


async def test_changed_terms_are_proposed_again_instead_of_executed() -> None:
    h = await bob(make_harness(confirmation_ttl_s=86_400))
    params = {"target_tier": "pro", "billing_cycle": "annual"}
    first = await h.act("change_plan", "cus_bob", params)
    assert "$5,350.80 is charged today" in first.data["summary"]
    h.next_turn()
    h.clock.advance(hours=8)  # past midnight UTC: one day less of the month to credit

    second = await h.act("change_plan", "cus_bob", params)

    assert second.status == "needs_confirmation"
    assert "$5,370.40 is charged today" in second.data["summary"]
    assert second.data["replaced_action_id"] == first.data["action_id"]
    assert h.crm.require("cus_bob").billing_cycle == "monthly"

    h.next_turn()
    third = await h.act("change_plan", "cus_bob", params)
    assert third.status == "ok" and third.action_outcome.receipt["charged_usd"] == 5370.4


async def test_a_proposal_for_one_customer_cannot_be_confirmed_as_another(h: Harness) -> None:
    await h.verify("cus_dan", pin=True)
    await h.act("cancel_subscription", "cus_dan", {"reason": "closing the studio"})
    dans_proposal = h.session.pending_action
    h.next_turn()
    await bob(h)
    assert h.session.pending_action is None  # dropped when the verified customer changed
    # Even if a stale proposal were still on the session, it names another customer.
    h.session.pending_action = dans_proposal

    result = await h.act("cancel_subscription", "cus_bob", {"reason": "closing the studio"})

    assert result.status == "needs_confirmation"
    assert result.proposed_action.params["customer_id"] == "cus_bob"
    assert h.crm.require("cus_dan").cancelled_at is None
    assert h.crm.require("cus_bob").cancelled_at is None


async def test_a_pending_action_survives_a_session_round_trip_through_json(h: Harness) -> None:
    await bob(h)
    await h.act("change_plan", "cus_bob", {"target_tier": "pro", "billing_cycle": "annual"})
    h.session = type(h.session).model_validate_json(h.session.model_dump_json())
    h.next_turn()

    result = await h.act(
        "change_plan", "cus_bob", {"target_tier": "pro", "billing_cycle": "annual"}
    )

    assert result.status == "ok"


# --------------------------------------------------------------------------- denials


async def test_not_eligible_says_whether_to_escalate(h: Harness) -> None:
    await h.verify("cus_erin", pin=True)

    result = await h.act("cancel_subscription", "cus_erin", {"reason": "switching vendors"})

    assert result.status == "denied" and result.error.code == "NOT_ELIGIBLE"
    assert not result.error.retryable
    assert "Marcus Webb" in result.error.message
    assert result.error.message.endswith("offer a handover with escalate_to_human.")
    assert result.data == {
        "eligible": False,
        "action": "cancel_subscription",
        "escalation_recommended": True,
        "csm_name": "Marcus Webb",
        "contract_end": "2027-01-31",
        "notice_deadline": "2026-11-02",
        "notice_deadline_passed": True,
    }
    assert h.session.pending_action is None and result.proposed_action is None

    await h.verify("cus_carol", pin=True)
    no_keys = await h.act("rotate_api_key", "cus_carol")
    assert no_keys.data["escalation_recommended"] is False
    assert "escalate_to_human" not in no_keys.error.message


async def test_frank_is_pointed_to_a_human_with_an_estimate(h: Harness) -> None:
    await h.verify("cus_frank", pin=True)

    result = await h.act("issue_refund", "cus_frank", {"charge_id": "ch_70455", "reason": "ask"})

    assert result.status == "denied"
    assert result.data["escalation_recommended"] is True
    assert result.data["prorated_estimate_usd"] == 3266.66
    assert h.crm.require("cus_frank").charge("ch_70455").status == "paid"


# --------------------------------------------------------------------------- each action end to end


async def confirm(
    h: Harness, action: str, customer_id: str, params: dict[str, Any] | None = None
) -> ToolResult:
    """Propose, move to the next turn, and execute. Returns the executed result."""
    proposal = await h.act(action, customer_id, params)
    assert proposal.status == "needs_confirmation", proposal.error
    h.next_turn()
    result = await h.act(action, customer_id, params)
    assert result.status == "ok", result.error
    assert result.action_outcome.status == "executed"
    assert result.action_outcome.action_id == proposal.data["action_id"]
    assert h.session.pending_action is None
    return result


async def test_extend_trial_end_to_end(h: Harness) -> None:
    await h.verify("cus_carol")
    await h.call("get_subscription", {"customer_id": "cus_carol"})

    result = await confirm(h, "extend_trial", "cus_carol")

    receipt = result.action_outcome.receipt
    assert re.fullmatch(r"TR-[0-9]{5}", receipt.pop("reference"))
    assert receipt == {
        "extension_days": 7,
        "trial_ends_on": "2026-12-09",
        "further_extensions_available": False,
    }
    carol = h.crm.require("cus_carol")
    assert carol.trial.extension_used and carol.trial.ends_at == NOW + timedelta(days=7)
    # The status the session already knew moved, and the change is mirrored.
    assert h.session.customer.subscription_status == "trialing"
    assert result.customer == h.session.customer

    h.next_turn()
    second = await h.act("extend_trial", "cus_carol")
    assert second.error.code == "NOT_ELIGIBLE" and "already been used" in second.error.message


async def test_upgrade_end_to_end_updates_the_session_tier(h: Harness) -> None:
    await h.verify("cus_carol", pin=True)

    result = await confirm(h, "change_plan", "cus_carol", {"target_tier": "pro"})

    receipt = result.action_outcome.receipt
    carol = h.crm.require("cus_carol")
    assert (carol.tier, carol.billing_cycle) == (Tier.PRO, "monthly")
    assert receipt["plan"] == "Pro monthly" and receipt["charged_usd"] == 49.0
    assert receipt["next_renewal_on"] == "2027-01-01"
    charge = carol.charge(receipt["charge_id"])
    assert (charge.amount_cents, charge.status) == (4_900, "paid")
    assert h.session.customer.tier is Tier.PRO
    assert result.customer is not None and result.customer.tier is Tier.PRO
    # Statuses the session never read are not invented by an action.
    assert result.customer.subscription_status is None


async def test_switch_to_annual_end_to_end(h: Harness) -> None:
    await bob(h)

    result = await confirm(
        h, "change_plan", "cus_bob", {"target_tier": "pro", "billing_cycle": "annual"}
    )

    record = h.crm.require("cus_bob")
    receipt = result.action_outcome.receipt
    assert record.billing_cycle == "annual"
    assert record.renewal_at == NOW + timedelta(days=365)
    assert receipt["charged_usd"] == 5350.8
    assert record.charge(receipt["charge_id"]).amount_cents == 535_080
    assert result.customer is None  # tier and known statuses did not move


async def test_scheduled_downgrade_end_to_end(h: Harness) -> None:
    await h.verify("cus_frank", pin=True)

    result = await confirm(h, "change_plan", "cus_frank", {"target_tier": "free"})

    assert result.action_outcome.receipt["effective_on"] == "2027-10-18"
    assert result.action_outcome.receipt["charged_usd"] == 0.0
    frank = h.crm.require("cus_frank")
    assert frank.tier is Tier.PRO  # nothing changes until renewal
    subscription = await h.call("get_subscription", {"customer_id": "cus_frank"})
    assert subscription.data["scheduled_change"] == {
        "target_tier": "free",
        "billing_cycle": None,
        "effective_on": "2027-10-18",
    }


async def test_cancellation_end_to_end(h: Harness) -> None:
    await bob(h)
    await h.call("get_subscription", {"customer_id": "cus_bob"})
    await h.call("get_contract_status", {"customer_id": "cus_bob"})

    result = await confirm(h, "cancel_subscription", "cus_bob", {"reason": "too expensive"})

    receipt = result.action_outcome.receipt
    assert re.fullmatch(r"CX-[0-9]{5}", receipt.pop("reference"))
    assert receipt == {
        "access_until": "2026-12-29",
        "auto_renew": False,
        "partial_period_refund": False,
    }
    assert h.session.customer.subscription_status == "cancelled"
    assert h.session.customer.contract_status == "cancelled"
    assert result.customer == h.session.customer
    subscription = await h.call("get_subscription", {"customer_id": "cus_bob"})
    assert subscription.data["status"] == "cancelled"
    assert subscription.data["renewal_date"] is None
    assert subscription.data["cancellation"] == {
        "cancelled_on": "2026-12-02",
        "access_until": "2026-12-29",
    }
    contract = await h.call("get_contract_status", {"customer_id": "cus_bob"})
    assert (contract.data["status"], contract.data["end_date"]) == ("cancelled", "2026-12-29")
    assert contract.data["auto_renew"] is False


async def test_password_reset_end_to_end_needs_only_the_email(h: Harness) -> None:
    await h.verify("cus_dan")

    result = await confirm(h, "reset_password", "cus_dan")

    receipt = result.action_outcome.receipt
    assert re.fullmatch(r"PW-[0-9]{5}", receipt.pop("reference"))
    assert receipt == {"sent_to": "d***@pastdue.example", "link_valid_minutes": 60}
    assert h.crm.require("cus_dan").password_reset_sent_at == NOW
    assert "dan@pastdue.example" not in result.to_model_content()


async def test_api_key_rotation_end_to_end_never_exposes_the_key(h: Harness) -> None:
    await h.verify("cus_alice", pin=True)
    old_suffix = h.crm.require("cus_alice").api_key_suffix

    result = await confirm(h, "rotate_api_key", "cus_alice")

    receipt = result.action_outcome.receipt
    record = h.crm.require("cus_alice")
    assert receipt["new_key_ends_with"] == record.api_key_suffix != old_suffix
    assert len(receipt["new_key_ends_with"]) == 4
    assert receipt["old_key_valid_until"] == (NOW + timedelta(hours=24)).isoformat()
    assert receipt["manage_at"] == "Settings > Security > API keys"
    assert "24 hours" in result.action_outcome.message


async def test_unlock_end_to_end(h: Harness) -> None:
    await h.verify("cus_frank", pin=True)
    not_locked = await h.act("unlock_account", "cus_frank")
    assert not_locked.error.code == "NOT_ELIGIBLE"
    assert not_locked.data["escalation_recommended"] is False
    h.crm.simulate_lockout("cus_frank")

    result = await confirm(h, "unlock_account", "cus_frank")

    assert result.action_outcome.receipt["unlocked"] is True
    frank = h.crm.require("cus_frank")
    assert not frank.is_locked(h.clock.now) and frank.failed_sign_ins == 0


async def test_a_lockout_that_expires_before_confirmation_fails_cleanly(h: Harness) -> None:
    await h.verify("cus_frank", pin=True)
    h.crm.simulate_lockout("cus_frank")
    proposal = await h.act("unlock_account", "cus_frank")
    h.next_turn()
    h.clock.advance(minutes=31)
    h.session.pending_action.expires_at = h.clock.now + timedelta(minutes=5)

    result = await h.act("unlock_account", "cus_frank")

    assert result.error.code == "NOT_ELIGIBLE"
    assert result.action_outcome.status == "failed"
    assert result.action_outcome.action_id == proposal.data["action_id"]


@pytest.mark.parametrize(
    ("action", "customer_id", "params", "message"),
    [
        ("issue_refund", "cus_bob", REFUND, "Issuing the refund"),
        ("extend_trial", "cus_carol", {}, "Extending the trial"),
        ("change_plan", "cus_carol", {"target_tier": "pro"}, "Updating the plan"),
        ("cancel_subscription", "cus_bob", {"reason": "done"}, "Cancelling the subscription"),
        ("reset_password", "cus_erin", {}, "Sending the reset link"),
        ("rotate_api_key", "cus_dan", {}, "Rotating the API key"),
    ],
)
async def test_progress_says_what_is_being_done(
    h: Harness, action: str, customer_id: str, params: dict[str, Any], message: str
) -> None:
    await h.verify(customer_id, pin=True)
    await confirm(h, action, customer_id, params)

    assert h.progress.messages[-1] == message
    assert h.progress.events[-1][1] == 0.8
