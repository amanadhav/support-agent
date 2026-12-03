"""ToolsSettings, the factory, and the package surface the container builds on."""

from __future__ import annotations

import os
from datetime import timedelta

import pytest
from pydantic import ValidationError

import app.tools as tools
from app.contracts.domain import ChaosFlags
from app.contracts.interfaces import ToolContext, ToolRegistry
from app.core.clock import utc_now
from app.tools import CrmToolRegistry, MockCrm, ToolsSettings, build_tool_registry
from app.tools.formatting import days_between

from .support import EMAILS, NOW, FakeClock, make_settings, new_session


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in list(os.environ):
        if name.upper().startswith("TOOLS_"):
            monkeypatch.delenv(name)
    return monkeypatch


def test_defaults(clean_env: pytest.MonkeyPatch) -> None:
    settings = ToolsSettings(_env_file=None)

    assert settings.model_dump() == {
        "latency_ms": 250,
        "latency_jitter": 0.3,
        "max_retries": 2,
        "retry_backoff_ms": 200,
        "retry_backoff_max_ms": 2_000,
        "attempt_timeout_ms": 10_000,
        "confirmation_ttl_s": 600,
        "docs_top_k": 4,
        "docs_passage_chars": 600,
    }


def test_values_come_from_tools_prefixed_environment_variables(
    clean_env: pytest.MonkeyPatch,
) -> None:
    clean_env.setenv("TOOLS_LATENCY_MS", "0")
    clean_env.setenv("TOOLS_MAX_RETRIES", "4")
    clean_env.setenv("TOOLS_CONFIRMATION_TTL_S", "120")
    clean_env.setenv("LATENCY_MS", "999")  # no prefix: not ours
    clean_env.setenv("TOOLS_UNKNOWN_SWITCH", "ignored")

    settings = ToolsSettings(_env_file=None)

    assert (settings.latency_ms, settings.max_retries, settings.confirmation_ttl_s) == (0, 4, 120)


@pytest.mark.parametrize(
    "bad",
    [
        {"latency_ms": -1},
        {"latency_jitter": 1.5},
        {"max_retries": -1},
        {"max_retries": 50},
        {"attempt_timeout_ms": -5},
        {"confirmation_ttl_s": 0},
        {"docs_top_k": 0},
    ],
)
def test_out_of_range_values_are_rejected(bad: dict[str, float]) -> None:
    with pytest.raises(ValidationError):
        ToolsSettings(_env_file=None, **bad)


def test_factory_builds_a_registry_that_satisfies_the_protocol() -> None:
    registry = build_tool_registry()

    assert isinstance(registry, CrmToolRegistry)
    assert isinstance(registry, ToolRegistry)
    assert isinstance(registry.crm_for("sess_a"), MockCrm)
    assert abs(registry.crm_for("sess_a").now() - utc_now()) < timedelta(seconds=5)
    assert [spec.name for spec in registry.specs(new_session())] == list(tools.TOOL_NAMES)


def test_each_factory_call_gets_its_own_crm() -> None:
    first, second = build_tool_registry(), build_tool_registry()
    first.crm_for("sess_a").refund_charge("cus_bob", "ch_80012")
    assert second.crm_for("sess_a").require("cus_bob").charge("ch_80012").status == "paid"


def test_the_clock_drives_the_seed_dates() -> None:
    clock = FakeClock(NOW + timedelta(days=1000))
    registry = build_tool_registry(make_settings(), clock=clock)

    charge = registry.crm_for("sess_a").require("cus_bob").charge("ch_80012")
    assert days_between(charge.charged_at, clock.now) == 3


async def test_factory_registry_runs_a_tool_chain_end_to_end() -> None:
    registry = build_tool_registry(make_settings(), clock=FakeClock())
    session = new_session()

    def ctx(turn: int) -> ToolContext:
        return ToolContext(session=session, turn_index=turn)

    verified = await registry.execute(
        "verify_identity", {"email": EMAILS["cus_bob"], "pin_last2": "17"}, ctx(1)
    )
    subscription = await registry.execute("get_subscription", {"customer_id": "cus_bob"}, ctx(1))
    refund = {
        "action": "issue_refund",
        "customer_id": "cus_bob",
        "params": {"charge_id": "ch_80012", "reason": "charged twice"},
    }
    proposed = await registry.execute("execute_action", refund, ctx(1))
    executed = await registry.execute("execute_action", refund, ctx(2))

    assert [r.status for r in (verified, subscription, proposed, executed)] == [
        "ok",
        "ok",
        "needs_confirmation",
        "ok",
    ]
    assert executed.action_outcome.receipt["amount_usd"] == 588.0
    assert session.customer.subscription_status == "active"


async def test_settings_reach_the_pipeline(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("TOOLS_LATENCY_MS", "0")
    clean_env.setenv("TOOLS_RETRY_BACKOFF_MS", "0")
    clean_env.setenv("TOOLS_MAX_RETRIES", "1")
    registry = build_tool_registry(ToolsSettings(_env_file=None), clock=FakeClock())

    result = await registry.execute(
        "verify_identity",
        {"email": EMAILS["cus_bob"]},
        ToolContext(session=new_session(), turn_index=1, chaos=ChaosFlags(tool_failure="always")),
    )

    assert result.status == "error" and result.attempts == 2


def test_demo_accounts_and_reset_are_reachable_from_the_registry() -> None:
    registry = build_tool_registry(make_settings(), clock=FakeClock())
    registry.crm_for("sess_a").refund_charge("cus_bob", "ch_80012")

    assert [account.email for account in registry.demo_accounts()] == list(EMAILS.values())
    registry.reset()
    assert registry.crm_for("sess_a").require("cus_bob").charge("ch_80012").status == "paid"


def test_package_exports_what_the_container_needs() -> None:
    assert set(tools.__all__) == {
        "TOOL_NAMES",
        "TOOL_SPECS",
        "CrmToolRegistry",
        "ErrorCode",
        "MockCrm",
        "ToolsSettings",
        "build_tool_registry",
        "cancel_pending",
    }
    assert all(hasattr(tools, name) for name in tools.__all__)
    assert {code.value for code in tools.ErrorCode} == {
        "UNKNOWN_TOOL",
        "INVALID_INPUT",
        "NOT_VERIFIED",
        "CUSTOMER_MISMATCH",
        "PIN_REQUIRED",
        "PIN_INCORRECT",
        "VERIFICATION_LOCKED",
        "NOT_ELIGIBLE",
        "CONFIRMATION_REQUIRED",
        "CONFIRMATION_EXPIRED",
        "RETRIEVAL_UNAVAILABLE",
        "UPSTREAM_TIMEOUT",
        "UPSTREAM_ERROR",
        "INTERNAL_ERROR",
    }
