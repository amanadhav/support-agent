"""Validated tool inputs: one pydantic model per tool, and one per execute_action action.

The JSON Schemas in app.tools.specs tell the model what to send. These models are what the
registry trusts: whatever the model sends is parsed here before any gate or tool runs, and
a test keeps the two in step.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, get_args

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    field_validator,
)

from app.contracts.domain import Tier

from .records import BillingCycle, Priority

ActionName = Literal[
    "issue_refund",
    "extend_trial",
    "change_plan",
    "cancel_subscription",
    "reset_password",
    "rotate_api_key",
    "unlock_account",
]
ACTION_NAMES: tuple[str, ...] = get_args(ActionName)
Category = Literal["billing", "technical", "security", "account", "sales"]

# Explicit character classes: \d and \s would also accept non-ASCII digits and spaces.
EMAIL_PATTERN = r"^[^@ \t\r\n]+@[^@ \t\r\n]+\.[^@ \t\r\n]+$"
PIN_LAST2_PATTERN = r"^[0-9]{2}$"

Identifier = Annotated[str, StringConstraints(min_length=1, max_length=64)]
Reason = Annotated[str, StringConstraints(min_length=3, max_length=500)]


class ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)


class VerifyIdentityInput(ToolInput):
    email: Annotated[str, StringConstraints(max_length=254, pattern=EMAIL_PATTERN)]
    pin_last2: Annotated[str, StringConstraints(pattern=PIN_LAST2_PATTERN)] | None = None


class CustomerLookupInput(ToolInput):
    customer_id: Identifier


class SearchTierDocsInput(ToolInput):
    query: Annotated[str, StringConstraints(min_length=2, max_length=500)]
    tier: Tier | None = None


class EscalateInput(ToolInput):
    reason: Reason
    summary: Annotated[str, StringConstraints(min_length=3, max_length=4000)]
    priority: Priority | None = None
    category: Category | None = None


# --------------------------------------------------------------------------- execute_action


class NoParams(ToolInput):
    """Params of an action that takes none. Still a model so stray keys are rejected."""


class RefundParams(ToolInput):
    charge_id: Identifier
    reason: Reason


class ChangePlanParams(ToolInput):
    target_tier: Literal["free", "pro"]
    billing_cycle: BillingCycle | None = None

    @field_validator("target_tier", mode="before")
    @classmethod
    def _enterprise_goes_through_sales(cls, value: Any) -> Any:
        if isinstance(value, str) and value.strip().lower() == Tier.ENTERPRISE.value:
            raise ValueError(
                "moving to Enterprise goes through sales: call escalate_to_human with "
                "category sales"
            )
        return value


class CancelParams(ToolInput):
    reason: Reason


class _ActionCall(ToolInput):
    customer_id: Identifier


class IssueRefundCall(_ActionCall):
    action: Literal["issue_refund"]
    params: RefundParams


class ExtendTrialCall(_ActionCall):
    action: Literal["extend_trial"]
    params: NoParams


class ChangePlanCall(_ActionCall):
    action: Literal["change_plan"]
    params: ChangePlanParams


class CancelSubscriptionCall(_ActionCall):
    action: Literal["cancel_subscription"]
    params: CancelParams


class ResetPasswordCall(_ActionCall):
    action: Literal["reset_password"]
    params: NoParams


class RotateApiKeyCall(_ActionCall):
    action: Literal["rotate_api_key"]
    params: NoParams


class UnlockAccountCall(_ActionCall):
    action: Literal["unlock_account"]
    params: NoParams


ActionCall = Annotated[
    IssueRefundCall
    | ExtendTrialCall
    | ChangePlanCall
    | CancelSubscriptionCall
    | ResetPasswordCall
    | RotateApiKeyCall
    | UnlockAccountCall,
    Field(discriminator="action"),
]

ACTION_CALL_ADAPTER: TypeAdapter[ActionCall] = TypeAdapter(ActionCall)


# --------------------------------------------------------------------------- error wording

_NOT_AN_OBJECT = frozenset({"model_type", "dict_type", "model_attributes_type"})
_BAD_ACTION = frozenset({"union_tag_invalid", "union_tag_not_found"})
_PATTERN_HINTS = {
    "email": "must be a full email address, for example name@company.example",
    "pin_last2": 'must be a string of exactly two digits, for example "07"',
}
_MAX_MESSAGE_CHARS = 600


def describe_problems(exc: ValidationError, *, limit: int = 5) -> str:
    """Turn a validation error into one line the model can act on.

    Rejected values are left out on purpose: the line is sent back to the model and stored
    in traces, and the input may hold PIN digits or an email address.
    """
    errors = exc.errors(include_url=False, include_context=False, include_input=False)
    problems: list[str] = []
    for error in errors[:limit]:
        if error["type"] in _BAD_ACTION:
            problems.append(f"action: must be one of {', '.join(ACTION_NAMES)}")
            continue
        # A tagged union puts the action name first in the path. It is not a field.
        path = ".".join(str(part) for part in error["loc"] if part not in ACTION_NAMES)
        problems.append(f"{path or 'input'}: {_wording(error['type'], error['loc'], error['msg'])}")
    if len(errors) > limit:
        problems.append(f"and {len(errors) - limit} more")
    return "; ".join(problems)[:_MAX_MESSAGE_CHARS]


def _wording(kind: str, loc: tuple[int | str, ...], message: str) -> str:
    if kind in _NOT_AN_OBJECT:
        return "must be a JSON object"
    if kind == "string_pattern_mismatch" and loc and loc[-1] in _PATTERN_HINTS:
        return _PATTERN_HINTS[str(loc[-1])]
    return message.removeprefix("Value error, ")
