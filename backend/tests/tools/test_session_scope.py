"""CRM state belongs to one conversation: it persists across turns and never leaks."""

from __future__ import annotations

import random

from app.tools.crm import MockCrm
from app.tools.registry import CrmToolRegistry

from .support import FakeClock, Harness, make_settings

REFUND = {"charge_id": "ch_80012", "reason": "charged twice"}


async def refund_bob(h: Harness) -> None:
    """Bob's demo journey: verify with PIN, look up, propose, confirm, receipt."""
    await h.verify("cus_bob", pin=True)
    assert (await h.call("get_subscription", {"customer_id": "cus_bob"})).status == "ok"
    proposal = await h.act("issue_refund", "cus_bob", REFUND)
    assert proposal.status == "needs_confirmation"
    h.next_turn()
    done = await h.act("issue_refund", "cus_bob", REFUND)
    assert done.status == "ok"
    assert done.action_outcome.receipt["amount_usd"] == 588.0


async def bob_charge_status(h: Harness) -> str:
    data = (await h.call("get_subscription", {"customer_id": "cus_bob"})).data
    (charge,) = [c for c in data["recent_charges"] if c["charge_id"] == "ch_80012"]
    return charge["status"]


async def test_two_sessions_each_complete_bobs_refund(h: Harness) -> None:
    await refund_bob(h)
    await refund_bob(h.other_session("sess_second"))


async def test_a_refund_in_one_session_is_invisible_to_another(h: Harness) -> None:
    await refund_bob(h)
    other = h.other_session("sess_second")
    await other.verify("cus_bob")

    assert await bob_charge_status(h) == "refunded"
    assert await bob_charge_status(other) == "paid"


async def test_state_persists_across_turns_in_one_session(h: Harness) -> None:
    await refund_bob(h)
    h.next_turn()
    h.next_turn()

    assert await bob_charge_status(h) == "refunded"
    again = await h.act("issue_refund", "cus_bob", REFUND)
    assert again.status == "denied" and again.error.code == "NOT_ELIGIBLE"


def test_the_least_recently_used_session_is_evicted() -> None:
    registry = CrmToolRegistry(
        lambda: MockCrm(FakeClock(), rng=random.Random(7)), make_settings(), max_sessions=2
    )
    first = registry.crm_for("sess_a")
    first.refund_charge("cus_bob", "ch_80012")
    second = registry.crm_for("sess_b")
    assert registry.crm_for("sess_a") is first  # sess_a is used again, sess_b is now oldest

    registry.crm_for("sess_c")

    assert registry.session_count() == 2
    assert registry.crm_for("sess_a") is first
    assert first.require("cus_bob").charge("ch_80012").status == "refunded"
    returning = registry.crm_for("sess_b")
    assert returning is not second  # evicted, so it starts again from the seed
    assert returning.require("cus_bob").charge("ch_80012").status == "paid"


async def test_reset_clears_every_session(h: Harness) -> None:
    await refund_bob(h)
    other = h.other_session("sess_second")
    other.crm.refund_charge("cus_bob", "ch_80012")

    h.registry.reset()

    assert h.registry.session_count() == 0
    assert h.crm.require("cus_bob").charge("ch_80012").status == "paid"
    assert other.crm.require("cus_bob").charge("ch_80012").status == "paid"


def test_demo_accounts_need_no_session(h: Harness) -> None:
    h.crm.refund_charge("cus_bob", "ch_80012")
    accounts = h.registry.demo_accounts()

    assert "bob@startup.example" in [account.email for account in accounts]
    assert h.registry.session_count() == 1
