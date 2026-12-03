"""Tool specs: strict schemas that stay in step with the models that validate the input."""

from __future__ import annotations

from typing import Any, get_args

import pytest
from pydantic import BaseModel

from app.contracts.domain import Tier, VerificationLevel
from app.contracts.llm import ToolSpec
from app.tools.inputs import (
    ACTION_NAMES,
    PIN_LAST2_PATTERN,
    CancelParams,
    Category,
    ChangePlanParams,
    CustomerLookupInput,
    EscalateInput,
    NoParams,
    RefundParams,
    SearchTierDocsInput,
    VerifyIdentityInput,
)
from app.tools.records import BillingCycle, Priority
from app.tools.specs import TOOL_NAMES, TOOL_SPECS

from .support import Harness

SPECS = {spec.name: spec for spec in TOOL_SPECS}
INPUT_MODELS: dict[str, type[BaseModel]] = {
    "verify_identity": VerifyIdentityInput,
    "get_subscription": CustomerLookupInput,
    "get_contract_status": CustomerLookupInput,
    "search_tier_docs": SearchTierDocsInput,
    "escalate_to_human": EscalateInput,
}


def objects_in(schema: dict[str, Any]) -> list[dict[str, Any]]:
    """Every object schema in the tree, the root included."""
    found = [schema] if schema.get("type") == "object" else []
    for child in schema.get("properties", {}).values():
        found.extend(objects_in(child))
    return found


def test_the_six_tools_are_offered_in_a_stable_order() -> None:
    assert TOOL_NAMES == (
        "verify_identity",
        "get_subscription",
        "get_contract_status",
        "search_tier_docs",
        "execute_action",
        "escalate_to_human",
    )
    assert all(isinstance(spec, ToolSpec) for spec in TOOL_SPECS)


@pytest.mark.parametrize("spec", TOOL_SPECS, ids=lambda spec: spec.name)
def test_schemas_are_strict(spec: ToolSpec) -> None:
    schema = spec.input_schema
    assert schema["type"] == "object"
    assert isinstance(schema["required"], list) and schema["required"]
    for node in objects_in(schema):
        assert node["additionalProperties"] is False
        assert set(node.get("required", [])) <= set(node["properties"])
        for name, prop in node["properties"].items():
            assert prop["type"] in {"string", "object"}, name
            assert len(prop["description"]) > 15, f"{name} needs a description"


@pytest.mark.parametrize("spec", TOOL_SPECS, ids=lambda spec: spec.name)
def test_descriptions_tell_the_model_when_to_call_and_what_a_refusal_means(
    spec: ToolSpec,
) -> None:
    text = spec.description
    assert len(text) > 300
    assert "Returns" in text or "returns" in text
    assert "means" in text or "No verification is needed" in text


def test_account_tools_document_their_gate_codes() -> None:
    for name in ("get_subscription", "get_contract_status", "execute_action"):
        assert "NOT_VERIFIED" in SPECS[name].description
        assert "CUSTOMER_MISMATCH" in SPECS[name].description
    action = SPECS["execute_action"].description
    for code in ("PIN_REQUIRED", "NOT_ELIGIBLE", "CONFIRMATION_REQUIRED", "CONFIRMATION_EXPIRED"):
        assert code in action
    identity = SPECS["verify_identity"].description
    assert "PIN_INCORRECT" in identity and "VERIFICATION_LOCKED" in identity
    assert "RETRIEVAL_UNAVAILABLE" in SPECS["search_tier_docs"].description
    assert all(
        level.value in identity for level in (VerificationLevel.EMAIL, VerificationLevel.PIN)
    )


@pytest.mark.parametrize("name", INPUT_MODELS)
def test_schema_fields_match_the_validation_model(name: str) -> None:
    schema, model = SPECS[name].input_schema, INPUT_MODELS[name]
    assert set(schema["properties"]) == set(model.model_fields)
    assert set(schema["required"]) == {
        field for field, info in model.model_fields.items() if info.is_required()
    }


def test_execute_action_schema_matches_the_action_models() -> None:
    schema = SPECS["execute_action"].input_schema
    assert set(schema["properties"]) == {"action", "customer_id", "params"}
    assert schema["required"] == ["action", "customer_id", "params"]
    assert schema["properties"]["action"]["enum"] == list(ACTION_NAMES)
    param_fields: set[str] = set()
    for model in (NoParams, RefundParams, ChangePlanParams, CancelParams):
        param_fields |= set(model.model_fields)
    assert set(schema["properties"]["params"]["properties"]) == param_fields


def test_enums_match_the_contract_types() -> None:
    params = SPECS["execute_action"].input_schema["properties"]["params"]["properties"]
    assert params["target_tier"]["enum"] == ["free", "pro"]
    assert params["billing_cycle"]["enum"] == list(get_args(BillingCycle))
    docs = SPECS["search_tier_docs"].input_schema["properties"]
    assert docs["tier"]["enum"] == [tier.value for tier in Tier]
    escalate = SPECS["escalate_to_human"].input_schema["properties"]
    assert escalate["priority"]["enum"] == list(get_args(Priority))
    assert escalate["category"]["enum"] == list(get_args(Category))
    pin = SPECS["verify_identity"].input_schema["properties"]["pin_last2"]
    assert pin["pattern"] == PIN_LAST2_PATTERN


def test_action_names_cover_the_seven_actions() -> None:
    assert ACTION_NAMES == (
        "issue_refund",
        "extend_trial",
        "change_plan",
        "cancel_subscription",
        "reset_password",
        "rotate_api_key",
        "unlock_account",
    )


async def test_the_tool_list_does_not_depend_on_the_session(h: Harness) -> None:
    before = h.registry.specs(h.session)
    await h.verify("cus_bob", pin=True)
    after = h.registry.specs(h.session)
    assert before == after == list(TOOL_SPECS)


def test_callers_get_copies_they_may_reshape(h: Harness) -> None:
    """A provider adapter that rewrites a schema in place must not corrupt the next call."""
    handed_out = h.registry.specs(h.session)
    handed_out[0].input_schema["properties"].clear()
    handed_out[0].input_schema["strict"] = True
    handed_out.clear()

    assert h.registry.specs(h.session) == list(TOOL_SPECS)
    assert "email" in TOOL_SPECS[0].input_schema["properties"]
    assert "strict" not in TOOL_SPECS[0].input_schema


@pytest.mark.parametrize(
    ("tool", "field"),
    [
        ("verify_identity", "email"),
        ("get_subscription", "customer_id"),
        ("search_tier_docs", "query"),
        ("escalate_to_human", "reason"),
        ("escalate_to_human", "summary"),
    ],
)
def test_schema_advertises_the_length_limits_pydantic_enforces(tool: str, field: str) -> None:
    advertised = SPECS[tool].input_schema["properties"][field]
    enforced = INPUT_MODELS[tool].model_json_schema()["properties"][field]
    assert advertised.get("minLength") == enforced.get("minLength")
    assert advertised["maxLength"] == enforced["maxLength"]


def test_execute_action_reason_advertises_its_length_limits() -> None:
    reason = SPECS["execute_action"].input_schema["properties"]["params"]["properties"]["reason"]
    assert (reason["minLength"], reason["maxLength"]) == (3, 500)
