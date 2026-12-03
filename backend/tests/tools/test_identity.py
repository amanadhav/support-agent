"""verify_identity: email level, PIN step-up, the three-strike lock, and session side effects."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.contracts.domain import PendingAction, Tier, VerificationLevel
from app.tools.pin_attempts import PinAttemptTracker

from .support import EMAILS, NOW, PINS, Harness

BOB = EMAILS["cus_bob"]


@pytest.mark.parametrize("email", [BOB, "BOB@STARTUP.EXAMPLE", "Bob@Startup.Example"])
async def test_email_match_is_case_insensitive_and_grants_email_level(
    h: Harness, email: str
) -> None:
    result = await h.call("verify_identity", {"email": email})

    assert result.status == "ok"
    assert result.data["verified"] is True
    assert result.data["customer_id"] == "cus_bob"
    assert result.data["name"] == "Bob Tran"
    assert result.data["tier"] == "pro"
    assert result.data["level"] == "email"
    customer = h.session.customer
    assert customer is not None
    assert (customer.customer_id, customer.name, customer.company) == (
        "cus_bob",
        "Bob Tran",
        "Launchpad Labs",
    )
    assert customer.email == "bob@startup.example"
    assert (customer.tier, customer.verification) == (Tier.PRO, VerificationLevel.EMAIL)
    assert (customer.subscription_status, customer.contract_status) == (None, None)
    assert result.customer == customer


@pytest.mark.parametrize("customer_id", list(EMAILS))
async def test_correct_pin_raises_the_level_to_pin(h: Harness, customer_id: str) -> None:
    result = await h.call(
        "verify_identity", {"email": EMAILS[customer_id], "pin_last2": PINS[customer_id]}
    )

    assert result.status == "ok" and result.data["level"] == "pin"
    assert h.session.customer is not None
    assert h.session.customer.customer_id == customer_id
    assert h.session.customer.verification is VerificationLevel.PIN
    assert result.customer == h.session.customer


async def test_progress_narrates_the_lookup(h: Harness) -> None:
    await h.call("verify_identity", {"email": BOB, "pin_last2": "17"})
    assert h.progress.messages == [
        "Looking up the account",
        "Matching the email on file",
        "Checking the PIN digits",
    ]


@pytest.mark.parametrize("pin", [None, "17", "00"])
async def test_unknown_email_gives_no_hint_about_the_account(h: Harness, pin: str | None) -> None:
    tool_input = {"email": "nobody@startup.example"}
    if pin is not None:
        tool_input["pin_last2"] = pin
    result = await h.call("verify_identity", tool_input)

    assert result.status == "ok"
    assert result.error is None
    assert result.data["verified"] is False
    assert set(result.data) == {"verified", "message"}
    assert "could not be verified" in result.data["message"]
    assert "no account" not in result.data["message"].lower()
    assert h.session.customer is None and result.customer is None


async def test_unknown_email_does_not_use_up_pin_attempts(h: Harness) -> None:
    for _ in range(5):
        await h.call("verify_identity", {"email": "nobody@startup.example", "pin_last2": "00"})
    result = await h.call("verify_identity", {"email": BOB, "pin_last2": "17"})
    assert result.status == "ok" and result.data["level"] == "pin"


async def test_wrong_pin_is_denied_with_the_attempts_remaining(h: Harness) -> None:
    result = await h.call("verify_identity", {"email": BOB, "pin_last2": "99"})

    assert result.status == "denied"
    assert result.error is not None and result.error.code == "PIN_INCORRECT"
    assert not result.error.retryable
    assert "Attempts remaining: 2" in result.error.message
    assert result.data == {"pin_verified": False, "pin_attempts_remaining": 2, "level": "none"}
    # A failed PIN grants nothing, not even the email level.
    assert h.session.customer is None and result.customer is None
    assert "99" not in result.to_model_content()


async def test_wrong_pin_keeps_an_email_level_already_earned(h: Harness) -> None:
    await h.verify("cus_bob")
    result = await h.call("verify_identity", {"email": BOB, "pin_last2": "99"})

    assert result.status == "denied" and result.data["level"] == "email"
    assert h.session.customer is not None
    assert h.session.customer.verification is VerificationLevel.EMAIL


async def test_three_wrong_pins_lock_verification_for_the_session(h: Harness) -> None:
    first = await h.call("verify_identity", {"email": BOB, "pin_last2": "01"})
    second = await h.call("verify_identity", {"email": BOB, "pin_last2": "02"})
    third = await h.call("verify_identity", {"email": BOB, "pin_last2": "03"})

    assert (first.error.code, first.data["pin_attempts_remaining"]) == ("PIN_INCORRECT", 2)
    assert (second.error.code, second.data["pin_attempts_remaining"]) == ("PIN_INCORRECT", 1)
    assert third.status == "denied"
    assert third.error.code == "VERIFICATION_LOCKED"
    assert third.data == {"pin_verified": False, "pin_attempts_remaining": 0, "locked": True}
    assert "escalate_to_human" in third.error.message

    # The correct PIN no longer helps, for this or any other account.
    for customer_id in ("cus_bob", "cus_alice"):
        locked = await h.call(
            "verify_identity", {"email": EMAILS[customer_id], "pin_last2": PINS[customer_id]}
        )
        assert locked.status == "denied" and locked.error.code == "VERIFICATION_LOCKED"
    assert h.session.customer is None


async def test_a_locked_session_keeps_read_only_access_by_email(h: Harness) -> None:
    for wrong in ("01", "02", "03"):
        await h.call("verify_identity", {"email": BOB, "pin_last2": wrong})

    result = await h.call("verify_identity", {"email": BOB})
    assert result.status == "ok" and result.data["level"] == "email"
    assert (await h.call("get_subscription", {"customer_id": "cus_bob"})).status == "ok"


async def test_locked_session_is_refused_before_any_lookup(h: Harness) -> None:
    for wrong in ("01", "02", "03"):
        await h.call("verify_identity", {"email": BOB, "pin_last2": wrong})
    h.progress.events.clear()

    known = await h.call("verify_identity", {"email": BOB, "pin_last2": "17"})
    unknown = await h.call("verify_identity", {"email": "nobody@x.example", "pin_last2": "17"})

    # Identical answers: a locked session cannot probe which emails exist.
    assert known.to_model_content() == unknown.to_model_content()
    assert "Matching the email on file" not in h.progress.messages


async def test_a_correct_pin_does_not_reset_the_wrong_attempt_count(h: Harness) -> None:
    """Otherwise verifying your own account would buy unlimited guesses at another one."""
    await h.call("verify_identity", {"email": EMAILS["cus_alice"], "pin_last2": "00"})
    await h.verify("cus_bob", pin=True)
    second = await h.call("verify_identity", {"email": EMAILS["cus_alice"], "pin_last2": "01"})
    third = await h.call("verify_identity", {"email": EMAILS["cus_alice"], "pin_last2": "02"})

    assert second.data["pin_attempts_remaining"] == 1
    assert third.error.code == "VERIFICATION_LOCKED"
    # The level Bob already earned is not taken away by the lock.
    assert h.session.customer is not None
    assert h.session.customer.customer_id == "cus_bob"
    assert h.session.customer.verification is VerificationLevel.PIN


async def test_the_lock_is_per_session(h: Harness) -> None:
    for wrong in ("01", "02", "03"):
        await h.call("verify_identity", {"email": BOB, "pin_last2": wrong})

    other = h.other_session()
    result = await other.call("verify_identity", {"email": BOB, "pin_last2": "17"})
    assert result.status == "ok" and result.data["level"] == "pin"


async def test_registry_reset_forgets_wrong_attempts(h: Harness) -> None:
    for wrong in ("01", "02", "03"):
        await h.call("verify_identity", {"email": BOB, "pin_last2": wrong})
    h.registry.reset()

    result = await h.call("verify_identity", {"email": BOB, "pin_last2": "17"})
    assert result.status == "ok"


async def test_confirming_the_email_again_does_not_downgrade_a_pin_verification(
    h: Harness,
) -> None:
    await h.verify("cus_bob", pin=True)
    again = await h.call("verify_identity", {"email": BOB})

    assert again.data["level"] == "pin"
    assert h.session.customer is not None
    assert h.session.customer.verification is VerificationLevel.PIN
    # Nothing changed, so there is no side effect to report.
    assert again.customer is None


async def test_statuses_survive_a_step_up_for_the_same_customer(h: Harness) -> None:
    await h.verify("cus_bob")
    await h.call("get_subscription", {"customer_id": "cus_bob"})
    await h.call("get_contract_status", {"customer_id": "cus_bob"})

    result = await h.verify("cus_bob", pin=True)

    assert result.customer is not None
    assert result.customer.verification is VerificationLevel.PIN
    assert result.customer.subscription_status == "active"
    assert result.customer.contract_status == "active"


async def test_switching_customer_starts_from_a_clean_context(h: Harness) -> None:
    await h.verify("cus_bob", pin=True)
    await h.call("get_subscription", {"customer_id": "cus_bob"})
    h.session.pending_action = PendingAction(
        action_id="act_stale",
        action="issue_refund",
        params={"customer_id": "cus_bob", "charge_id": "ch_80012"},
        summary="Refund $588.00",
        proposed_turn=1,
        created_at=NOW,
        expires_at=NOW + timedelta(minutes=10),
    )

    result = await h.verify("cus_carol")

    customer = h.session.customer
    assert customer is not None and customer.customer_id == "cus_carol"
    assert customer.verification is VerificationLevel.EMAIL
    assert (customer.subscription_status, customer.contract_status) == (None, None)
    assert result.customer == customer
    # Bob's proposal must not be confirmable by whoever verified as Carol.
    assert h.session.pending_action is None
    assert result.action_outcome is not None
    assert (result.action_outcome.action_id, result.action_outcome.status) == (
        "act_stale",
        "cancelled",
    )


async def test_reverifying_the_same_customer_keeps_the_pending_action(h: Harness) -> None:
    await h.verify("cus_bob", pin=True)
    proposal = await h.act("issue_refund", "cus_bob", {"charge_id": "ch_80012", "reason": "dup"})

    again = await h.verify("cus_bob", pin=True)

    assert again.action_outcome is None
    assert h.session.pending_action == proposal.proposed_action


def test_attempt_tracker_counts_down_and_stays_at_zero() -> None:
    tracker = PinAttemptTracker(max_attempts=3)
    assert tracker.remaining("s") == 3 and not tracker.is_locked("s")
    assert [tracker.record_failure("s") for _ in range(4)] == [2, 1, 0, 0]
    assert tracker.is_locked("s") and not tracker.is_locked("other")
    tracker.clear()
    assert tracker.remaining("s") == 3


def test_attempt_tracker_is_bounded_and_drops_the_oldest_sessions() -> None:
    tracker = PinAttemptTracker(max_attempts=3, max_sessions=2)
    tracker.record_failure("first")
    tracker.record_failure("second")
    tracker.record_failure("first")  # most recent again
    tracker.record_failure("third")

    assert tracker.remaining("second") == 3  # evicted
    assert tracker.remaining("first") == 1
    assert tracker.remaining("third") == 2
