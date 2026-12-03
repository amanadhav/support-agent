from __future__ import annotations

import pytest

from app.contracts.domain import ChaosFlags
from app.devtools import select_scenario


@pytest.mark.parametrize(
    ("text", "scenario"),
    [
        ("Can I get a refund three weeks after being charged?", "policy_answer"),
        ("What is your cancellation policy?", "policy_answer"),
        ("Which policies cover data retention?", "policy_answer"),
        ("I was charged twice this month.", "tool_chain"),
        ("i was CHARGED   TWICE", "tool_chain"),
        ("My email is bob@startup.example", "tool_chain"),
        ("I want a refund, reach me at alice@acme.example", "tool_chain"),
        ("What is the weather in Phoenix today?", "out_of_scope"),
        ("Tell me a joke", "out_of_scope"),
        ("Does the weather change my refund?", "policy_answer"),
        ("How do I rotate my API keys?", "policy_answer"),
        ("hello", "policy_answer"),
    ],
)
def test_wording_selects_the_scenario(text: str, scenario: str) -> None:
    assert select_scenario(text, ChaosFlags()) == scenario


@pytest.mark.parametrize(
    "flag", ["llm_timeout", "llm_rate_limit", "llm_server_error", "llm_all_down"]
)
def test_any_model_failure_flag_selects_the_degraded_scenario(flag: str) -> None:
    chaos = ChaosFlags(**{flag: True})

    assert select_scenario("I was charged twice, bob@startup.example", chaos) == "fallback_degraded"


def test_chaos_flags_for_other_layers_do_not_change_the_scenario() -> None:
    chaos = ChaosFlags(tool_failure="always", tool_slow_ms=500, retrieval_down=True)

    assert select_scenario("What is the weather like?", chaos) == "out_of_scope"
