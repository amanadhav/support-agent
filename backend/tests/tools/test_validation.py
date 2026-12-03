"""Input validation: whatever the model sends, execute() answers with a result it can act on."""

from __future__ import annotations

from typing import Any

import pytest

from app.contracts.domain import ChaosFlags
from app.tools.specs import TOOL_NAMES

from .support import Harness

GARBAGE: list[Any] = [
    None,
    [],
    "not an object",
    42,
    {},
    {"unexpected": 1},
    {"email": None},
    {"customer_id": ["cus_bob"]},
    {"query": {"nested": True}},
    {"action": "launch_missiles", "customer_id": "cus_bob", "params": {}},
    {"action": "issue_refund", "customer_id": "cus_bob", "params": "ch_80012"},
    {"reason": "", "summary": ""},
]


@pytest.mark.parametrize("name", TOOL_NAMES)
@pytest.mark.parametrize("tool_input", GARBAGE, ids=repr)
async def test_invalid_input_never_raises(h: Harness, name: str, tool_input: Any) -> None:
    result = await h.call(name, tool_input, chaos=ChaosFlags(tool_failure="always"))

    assert result.status == "error"
    assert result.error is not None
    assert result.error.code == "INVALID_INPUT"
    assert result.error.retryable is False
    assert result.error.message.startswith(f"Invalid input for {name}.")
    assert result.attempts == 1
    # Rejected before anything ran: no progress, no latency, no state.
    assert h.progress.events == [] and h.time.sleeps == []
    assert h.session.customer is None and h.session.tickets == []


@pytest.mark.parametrize("name", ["", "refund", "verify_identity ", "x" * 500, "__class__"])
async def test_unknown_tool_is_reported_with_the_available_names(h: Harness, name: str) -> None:
    result = await h.call(name, {"email": "bob@startup.example"})

    assert result.status == "error"
    assert result.error is not None and result.error.code == "UNKNOWN_TOOL"
    assert not result.error.retryable
    assert all(tool in result.error.message for tool in TOOL_NAMES)
    assert len(result.error.message) < 400
    assert h.session.customer is None


@pytest.mark.parametrize("name", [None, 7, ["verify_identity"], {"name": "verify_identity"}])
async def test_a_tool_name_that_is_not_a_string_is_unknown_too(h: Harness, name: Any) -> None:
    result = await h.call(name, {"email": "bob@startup.example"})
    assert result.status == "error" and result.error.code == "UNKNOWN_TOOL"


@pytest.mark.parametrize(
    ("name", "tool_input", "expected"),
    [
        ("verify_identity", {}, "email: Field required"),
        ("verify_identity", {"emial": "bob@startup.example"}, "emial: Extra inputs"),
        ("verify_identity", {"email": "bob"}, "email: must be a full email address"),
        (
            "verify_identity",
            {"email": "bob@startup.example", "pin_last2": "123"},
            "pin_last2: must be a string of exactly two digits",
        ),
        (
            "verify_identity",
            {"email": "bob@startup.example", "pin_last2": 17},
            "pin_last2: Input should be a valid string",
        ),
        ("get_subscription", {"customer_id": ""}, "customer_id: String should have at least 1"),
        ("search_tier_docs", {"query": "refunds", "tier": "gold"}, "tier: Input should be 'free'"),
        ("search_tier_docs", {"query": "x"}, "query: String should have at least 2"),
        (
            "escalate_to_human",
            {"reason": "wants a person", "summary": "Asked for a human.", "priority": "asap"},
            "priority: Input should be 'low', 'normal', 'high' or 'urgent'",
        ),
        (
            "execute_action",
            {"action": "refund", "customer_id": "cus_bob", "params": {}},
            "action: must be one of issue_refund, extend_trial",
        ),
        (
            "execute_action",
            {"customer_id": "cus_bob", "params": {}},
            "action: must be one of issue_refund",
        ),
        (
            "execute_action",
            {"action": "issue_refund", "customer_id": "cus_bob", "params": {}},
            "params.charge_id: Field required; params.reason: Field required",
        ),
        (
            "execute_action",
            {"action": "extend_trial", "customer_id": "cus_carol"},
            "params: Field required",
        ),
        (
            "execute_action",
            {"action": "extend_trial", "customer_id": "cus_carol", "params": None},
            "params: must be a JSON object",
        ),
        (
            "execute_action",
            {"action": "extend_trial", "customer_id": "cus_carol", "params": {"days": 30}},
            "params.days: Extra inputs are not permitted",
        ),
        (
            "execute_action",
            {"action": "change_plan", "customer_id": "cus_bob", "params": {"target_tier": "max"}},
            "params.target_tier: Input should be 'free' or 'pro'",
        ),
        (
            "execute_action",
            {
                "action": "change_plan",
                "customer_id": "cus_bob",
                "params": {"target_tier": "Enterprise"},
            },
            "params.target_tier: moving to Enterprise goes through sales: call "
            "escalate_to_human with category sales",
        ),
        (
            "execute_action",
            {
                "action": "change_plan",
                "customer_id": "cus_bob",
                "params": {"target_tier": "pro", "billing_cycle": "weekly"},
            },
            "params.billing_cycle: Input should be 'monthly' or 'annual'",
        ),
    ],
)
async def test_messages_name_the_field_and_the_fix(
    h: Harness, name: str, tool_input: dict[str, Any], expected: str
) -> None:
    result = await h.call(name, tool_input)

    assert result.error is not None and result.error.code == "INVALID_INPUT"
    assert expected in result.error.message
    assert result.error.message.endswith("Fix the input and call the tool again.")


async def test_rejected_values_are_not_echoed_back(h: Harness) -> None:
    result = await h.call(
        "verify_identity", {"email": "secret.person@private", "pin_last2": "7342"}
    )

    assert result.error is not None and result.error.code == "INVALID_INPUT"
    assert "secret.person" not in result.error.message
    assert "7342" not in result.error.message
    assert "secret.person" not in result.to_model_content()


async def test_long_error_lists_are_capped(h: Harness) -> None:
    flood = {f"field_{index}": index for index in range(50)}
    result = await h.call("get_subscription", flood)

    assert result.error is not None
    assert "and 46 more" in result.error.message
    assert len(result.error.message) < 800


async def test_non_ascii_digits_are_not_pin_digits(h: Harness) -> None:
    arabic_indic_17 = "١٧"
    result = await h.call(
        "verify_identity", {"email": "bob@startup.example", "pin_last2": arabic_indic_17}
    )
    assert result.error is not None and result.error.code == "INVALID_INPUT"


async def test_surrounding_whitespace_is_trimmed_before_validation(h: Harness) -> None:
    result = await h.call(
        "verify_identity", {"email": "  Bob@Startup.Example\n", "pin_last2": " 17 "}
    )
    assert result.status == "ok" and result.data["level"] == "pin"

    lookup = await h.call("get_subscription", {"customer_id": " cus_bob "})
    assert lookup.status == "ok"
