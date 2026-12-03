"""Retries, chaos, simulated latency, and the promise that execute() never raises."""

from __future__ import annotations

import asyncio
import logging
import random

import pytest

from app.contracts.domain import ChaosFlags
from app.tools.chaos import injected_failure
from app.tools.errors import ErrorCode
from app.tools.retry import RetryPolicy

from .support import EMAILS, FakeRetriever, Harness, make_harness

BOB = {"email": EMAILS["cus_bob"]}
ONCE = ChaosFlags(tool_failure="once")
ALWAYS = ChaosFlags(tool_failure="always")
TICKET = {"reason": "wants a person", "summary": "Asked for a human."}
REFUND = {"charge_id": "ch_80012", "reason": "charged twice"}


# --------------------------------------------------------------------------- chaos: once


async def test_once_fails_the_first_attempt_and_the_built_in_retry_recovers(h: Harness) -> None:
    result = await h.call("verify_identity", BOB, chaos=ONCE)

    assert result.status == "ok" and result.error is None
    assert result.attempts == 2
    assert h.session.customer.customer_id == "cus_bob"
    assert h.progress.messages == [
        "Looking up the account",
        "Retrying, attempt 2 of 3",
        "Matching the email on file",
    ]


async def test_once_applies_to_each_matching_call(h: Harness) -> None:
    first = await h.call("verify_identity", BOB, chaos=ONCE)
    second = await h.call("get_subscription", {"customer_id": "cus_bob"}, chaos=ONCE)
    assert (first.attempts, second.attempts) == (2, 2)
    assert second.status == "ok"


async def test_a_retried_call_applies_its_side_effect_exactly_once(h: Harness) -> None:
    ticket = await h.call("escalate_to_human", TICKET, chaos=ONCE)
    assert ticket.status == "ok" and ticket.attempts == 2
    assert len(h.session.tickets) == len(h.crm.tickets()) == 1

    wrong_pin = await h.call("verify_identity", {**BOB, "pin_last2": "99"}, chaos=ONCE)
    assert wrong_pin.attempts == 2
    assert wrong_pin.data["pin_attempts_remaining"] == 2  # counted once, not twice

    await h.verify("cus_bob", pin=True)
    await h.act("issue_refund", "cus_bob", REFUND)
    h.next_turn()
    executed = await h.act("issue_refund", "cus_bob", REFUND, chaos=ONCE)
    assert executed.status == "ok" and executed.attempts == 2
    assert executed.action_outcome.status == "executed"


# --------------------------------------------------------------------------- chaos: always


async def test_always_fails_every_attempt_and_reports_a_retryable_error(h: Harness) -> None:
    result = await h.call("verify_identity", BOB, chaos=ALWAYS)

    assert result.status == "error"
    assert result.error.code == "UPSTREAM_ERROR"
    assert result.error.retryable is True
    assert result.error.message.startswith(
        "The identity service did not answer after 3 attempts. Nothing was changed."
    )
    assert result.attempts == 3
    assert result.data == {} and result.customer is None
    assert h.session.customer is None
    assert h.progress.messages == [
        "Looking up the account",
        "Retrying, attempt 2 of 3",
        "Retrying, attempt 3 of 3",
    ]


async def test_always_leaves_no_side_effects_behind(h: Harness) -> None:
    ticket = await h.call("escalate_to_human", TICKET, chaos=ALWAYS)
    assert ticket.status == "error" and ticket.ticket is None
    assert h.session.tickets == [] and h.crm.tickets() == []

    await h.verify("cus_bob", pin=True)
    proposal = await h.act("issue_refund", "cus_bob", REFUND)
    h.next_turn()
    failed = await h.act("issue_refund", "cus_bob", REFUND, chaos=ALWAYS)
    assert failed.status == "error" and failed.action_outcome is None
    assert h.crm.require("cus_bob").charge("ch_80012").status == "paid"
    # The confirmed proposal is still there, so the same call works once the outage ends.
    assert h.session.pending_action == proposal.proposed_action
    assert (await h.act("issue_refund", "cus_bob", REFUND)).status == "ok"


async def test_the_number_of_attempts_follows_the_setting() -> None:
    no_retries = make_harness(max_retries=0)
    result = await no_retries.call("verify_identity", BOB, chaos=ONCE)
    assert result.status == "error" and result.attempts == 1
    assert "after 1 attempt." in result.error.message
    assert no_retries.progress.messages == ["Looking up the account"]

    patient = make_harness(max_retries=4)
    result = await patient.call("verify_identity", BOB, chaos=ALWAYS)
    assert result.attempts == 5
    assert patient.progress.messages[-1] == "Retrying, attempt 5 of 5"


# --------------------------------------------------------------------------- chaos: target


@pytest.mark.parametrize("mode", ["once", "always"])
async def test_a_target_limits_the_failure_to_one_tool(h: Harness, mode: str) -> None:
    chaos = ChaosFlags(tool_failure=mode, tool_failure_target="get_subscription")

    identity = await h.call("verify_identity", BOB, chaos=chaos)
    subscription = await h.call("get_subscription", {"customer_id": "cus_bob"}, chaos=chaos)
    contract = await h.call("get_contract_status", {"customer_id": "cus_bob"}, chaos=chaos)

    assert (identity.status, identity.attempts) == ("ok", 1)
    assert (contract.status, contract.attempts) == ("ok", 1)
    if mode == "once":
        assert (subscription.status, subscription.attempts) == ("ok", 2)
    else:
        assert (subscription.status, subscription.attempts) == ("error", 3)
        assert subscription.error.message.startswith("The billing system did not answer")


@pytest.mark.parametrize(
    ("flags", "tool", "attempt", "fails"),
    [
        (ChaosFlags(), "verify_identity", 1, False),
        (ONCE, "verify_identity", 1, True),
        (ONCE, "verify_identity", 2, False),
        (ALWAYS, "verify_identity", 1, True),
        (ALWAYS, "verify_identity", 9, True),
        (ChaosFlags(tool_failure="once", tool_failure_target="execute_action"), "x", 1, False),
        (ChaosFlags(tool_failure_target="execute_action"), "execute_action", 1, False),
    ],
)
def test_failure_injection_rules(flags: ChaosFlags, tool: str, attempt: int, fails: bool) -> None:
    failure = injected_failure(flags, tool, attempt)
    assert (failure is not None) is fails
    if failure is not None:
        assert failure.code is ErrorCode.UPSTREAM_ERROR and "simulated" in failure.message


# --------------------------------------------------------------------------- latency


async def test_slow_chaos_adds_latency_without_failing(h: Harness) -> None:
    result = await h.call("verify_identity", BOB, chaos=ChaosFlags(tool_slow_ms=1_500))

    assert result.status == "ok" and result.attempts == 1
    assert h.time.sleeps == [1.5]
    assert result.latency_ms == 1500.0


async def test_without_latency_or_chaos_nothing_sleeps(h: Harness) -> None:
    result = await h.call("verify_identity", BOB)
    assert h.time.sleeps == [] and result.latency_ms == 0.0


@pytest.mark.parametrize(
    ("name", "tool_input", "expected_s"),
    [
        ("verify_identity", BOB, 0.2),
        ("escalate_to_human", TICKET, 0.15),
        ("search_tier_docs", {"query": "refund window"}, 0.05),
    ],
)
async def test_simulated_latency_is_weighted_per_tool(
    name: str, tool_input: dict[str, str], expected_s: float
) -> None:
    h = make_harness(latency_ms=200)

    result = await h.call(name, tool_input, retriever=FakeRetriever())

    assert h.time.sleeps == [pytest.approx(expected_s)]
    assert result.latency_ms == pytest.approx(expected_s * 1000)


async def test_latency_jitter_stays_inside_its_band() -> None:
    h = make_harness(latency_ms=200, latency_jitter=0.5)
    for _ in range(50):
        await h.call("verify_identity", BOB)

    assert len(h.time.sleeps) == 50
    assert all(0.1 <= delay <= 0.3 for delay in h.time.sleeps)
    assert len(set(h.time.sleeps)) > 1


async def test_latency_ms_covers_latency_backoff_and_every_attempt() -> None:
    h = make_harness(latency_ms=200, retry_backoff_ms=100)

    result = await h.call(
        "verify_identity", BOB, chaos=ChaosFlags(tool_failure="always", tool_slow_ms=300)
    )

    latency, first_backoff, second_backoff = h.time.sleeps
    assert latency == pytest.approx(0.5)  # 200 ms simulated plus 300 ms chaos
    assert 0.05 <= first_backoff <= 0.1
    assert 0.1 <= second_backoff <= 0.2
    assert result.attempts == 3
    assert result.latency_ms == pytest.approx(sum(h.time.sleeps) * 1000, abs=0.01)


def test_backoff_doubles_up_to_the_cap() -> None:
    policy = RetryPolicy(max_retries=4, backoff_ms=200, backoff_max_ms=500)
    rng = random.Random(1)
    assert policy.max_attempts == 5
    for attempt, ceiling in [(1, 0.2), (2, 0.4), (3, 0.5), (4, 0.5)]:
        delays = [policy.delay_s(attempt, rng) for _ in range(100)]
        assert all(ceiling / 2 <= delay <= ceiling for delay in delays)
    assert RetryPolicy(max_retries=2, backoff_ms=0, backoff_max_ms=0).delay_s(1, rng) == 0.0


# --------------------------------------------------------------------------- never raises


async def test_a_bug_inside_a_tool_becomes_an_error_result(
    h: Harness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def explode(email: str) -> None:
        raise RuntimeError("database fell over")

    monkeypatch.setattr(h.crm, "find_by_email", explode)
    with caplog.at_level(logging.ERROR, logger="app.tools.registry"):
        result = await h.call("verify_identity", BOB)

    assert result.status == "error"
    assert result.error.code == "INTERNAL_ERROR"
    assert result.error.retryable is False
    assert "database fell over" not in result.to_model_content()
    assert result.attempts == 1  # an unknown failure is not retried: it may not be safe
    assert "Tool verify_identity raised an unexpected error" in caplog.text


async def test_failed_attempts_are_logged_without_customer_data(
    h: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="app.tools.registry"):
        await h.call("verify_identity", {**BOB, "pin_last2": "17"}, chaos=ONCE)

    assert caplog.messages == [
        "Tool verify_identity attempt 1 of 3 failed with UPSTREAM_ERROR: The system behind "
        "verify_identity answered 503 Service Unavailable (simulated)."
    ]


async def test_a_failing_progress_listener_does_not_fail_the_tool(h: Harness) -> None:
    async def broken(message: str, pct: float | None = None) -> None:
        raise ConnectionError("client went away")

    h.progress = broken  # type: ignore[assignment]

    result = await h.call("escalate_to_human", TICKET)

    assert result.status == "ok" and len(h.session.tickets) == 1


async def test_cancellation_is_not_swallowed(h: Harness) -> None:
    """An interrupted turn has to stop: cancelling is not a tool-level failure."""

    async def interrupted(message: str, pct: float | None = None) -> None:
        raise asyncio.CancelledError

    h.progress = interrupted  # type: ignore[assignment]

    with pytest.raises(asyncio.CancelledError):
        await h.call("escalate_to_human", TICKET)
    assert h.session.tickets == [] and h.crm.tickets() == []


async def test_progress_percentages_are_fractions(h: Harness) -> None:
    await h.call("verify_identity", {**BOB, "pin_last2": "17"}, chaos=ONCE)
    await h.act("issue_refund", "cus_bob", REFUND)
    h.next_turn()
    await h.act("issue_refund", "cus_bob", REFUND)

    assert len(h.progress.events) >= 6
    for message, pct in h.progress.events:
        assert message and message[0].isupper() and not message.endswith(".")
        assert pct is None or 0.0 < pct < 1.0
    assert dict(h.progress.events)["Retrying, attempt 2 of 3"] is None
