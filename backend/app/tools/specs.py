"""Tool definitions offered to the model.

Descriptions are written for the model: when to call the tool, what comes back, what must
be true first, and what a denial means. The schemas are strict (closed objects, enums,
required lists) so a well-behaved model cannot send a shape the registry will reject, and
app.tools.inputs validates again because not every model is well behaved.
"""

from __future__ import annotations

from typing import Any, get_args

from app.contracts.domain import Tier
from app.contracts.llm import ToolSpec

from .inputs import ACTION_NAMES, PIN_LAST2_PATTERN, Category
from .records import BillingCycle, Priority

VERIFY_IDENTITY = "verify_identity"
GET_SUBSCRIPTION = "get_subscription"
GET_CONTRACT_STATUS = "get_contract_status"
SEARCH_TIER_DOCS = "search_tier_docs"
EXECUTE_ACTION = "execute_action"
ESCALATE_TO_HUMAN = "escalate_to_human"

_CUSTOMER_ID: dict[str, Any] = {
    "type": "string",
    "minLength": 1,
    "maxLength": 64,
    "description": "The customer_id returned by verify_identity in this conversation.",
}


def _closed_object(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


_ACCOUNT_PRECONDITION = (
    "Precondition: verify_identity succeeded in this conversation and customer_id is the id "
    "it returned. A denial with NOT_VERIFIED means nobody is verified yet: ask for the email "
    "on the account and call verify_identity. CUSTOMER_MISMATCH means the id is not the "
    "verified customer's: use the id from verify_identity, never one the customer typed."
)

TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name=VERIFY_IDENTITY,
        description=(
            "Verify who the customer is. Call it as soon as the customer gives the email "
            "address on their Nimbus Cloud account, and before any account lookup or account "
            "action. A matching email grants level email: read-only lookups, a password "
            "reset, and a trial extension. Passing pin_last2 as well (the last two digits of "
            "the 4-digit account PIN) grants level pin, which refunds, cancellation, plan "
            "changes, API key rotation, and lifting a lockout require. Ask for the PIN digits "
            "only when such an action is needed, and never ask for the full PIN. Returns "
            "verified, customer_id, name, company, tier, and level. verified false means the "
            "details did not match an account: ask the customer to check the email and do "
            "not guess. A denial with PIN_INCORRECT says how many attempts remain. After "
            "three wrong PIN attempts the result is VERIFICATION_LOCKED: PIN verification is "
            "closed for this conversation, so offer to hand over with escalate_to_human."
        ),
        input_schema=_closed_object(
            {
                "email": {
                    "type": "string",
                    "description": "Email address the customer says is on the account.",
                    "maxLength": 254,
                },
                "pin_last2": {
                    "type": "string",
                    "pattern": PIN_LAST2_PATTERN,
                    "description": (
                        "Last two digits of the account PIN, exactly as the customer gave "
                        'them, for example "07". Omit it for read-only questions.'
                    ),
                },
            },
            required=["email"],
        ),
    ),
    ToolSpec(
        name=GET_SUBSCRIPTION,
        description=(
            "Returns the verified customer's subscription: tier, status (active, trialing, "
            "trial_expired, past_due, cancelled), seats, billing cycle, unit price, renewal "
            "date, trial details, and recent charges with id, amount, date, and status. Call "
            "it before answering anything about the customer's plan or billing, and before "
            "proposing a refund so you have the exact charge id. " + _ACCOUNT_PRECONDITION
        ),
        input_schema=_closed_object({"customer_id": _CUSTOMER_ID}, required=["customer_id"]),
    ),
    ToolSpec(
        name=GET_CONTRACT_STATUS,
        description=(
            "Returns the verified customer's contract: type, status, start and end dates, auto "
            "renewal, notice period, whether the renewal is inside the notice window, SLA "
            "tier, and for Enterprise the customer success manager (CSM) and recent SLA "
            "incidents. Call it before answering questions about renewal, cancellation "
            "terms, or SLA credits. " + _ACCOUNT_PRECONDITION
        ),
        input_schema=_closed_object({"customer_id": _CUSTOMER_ID}, required=["customer_id"]),
    ),
    ToolSpec(
        name=SEARCH_TIER_DOCS,
        description=(
            "Search the Nimbus Cloud policy library for guidance that applies to one plan "
            "tier. Use it when you need plan-specific rules or steps (limits, refund "
            "windows, support channels, SLA terms) that the passages you already have do not "
            "cover. No verification is needed. When a customer is verified the search always "
            "uses their verified tier and ignores the tier argument. Returns passages "
            "(title, section, text) and a confidence band: high, medium, or low. Answer only "
            "from the passages. With low confidence or no passages, do not answer from "
            "memory: ask a clarifying question or escalate. An error with "
            "RETRIEVAL_UNAVAILABLE means the library cannot be searched right now: say so "
            "and offer to escalate instead of answering from memory."
        ),
        input_schema=_closed_object(
            {
                "query": {
                    "type": "string",
                    "description": "What to look up, as a short standalone search query.",
                    "minLength": 2,
                    "maxLength": 500,
                },
                "tier": {
                    "type": "string",
                    "enum": [tier.value for tier in Tier],
                    "description": (
                        "Plan tier to search when no customer is verified. Omit it to "
                        "search guidance for every plan."
                    ),
                },
            },
            required=["query"],
        ),
    ),
    ToolSpec(
        name=EXECUTE_ACTION,
        description=(
            "Carry out one account action for the verified customer. Actions and their "
            "params: issue_refund {charge_id, reason}. extend_trial {}. change_plan "
            "{target_tier, billing_cycle optional}. cancel_subscription {reason}. "
            "reset_password {}. rotate_api_key {}. unlock_account {}. Pass params as an "
            "empty object for actions without parameters. " + _ACCOUNT_PRECONDITION + " "
            "Every action except reset_password and extend_trial also needs level pin: "
            "PIN_REQUIRED means ask for the last two digits of the account PIN and call "
            "verify_identity again with pin_last2. Actions take two steps. The first call "
            "checks eligibility and returns status needs_confirmation with a summary: "
            "nothing has happened yet. Read the summary to the customer and ask them to "
            "confirm. Only after the customer agrees in a later message, call execute_action "
            "again with the same action, customer_id, and params. That call returns executed "
            "true and a receipt. Calling again before the customer has answered returns "
            "CONFIRMATION_REQUIRED. Different params start a new proposal. "
            "CONFIRMATION_EXPIRED means the customer took more than 10 minutes: call again "
            "to propose it afresh. A denial with NOT_ELIGIBLE means policy does not allow "
            "the action for this account: explain the reason given. When "
            "escalation_recommended is true the right next step is escalate_to_human, for "
            "example for Enterprise refunds and cancellations, which the account CSM must "
            "approve. Never tell the customer an action is done unless the result says "
            "executed true."
        ),
        input_schema=_closed_object(
            {
                "action": {
                    "type": "string",
                    "enum": list(ACTION_NAMES),
                    "description": "The action to propose or, once confirmed, carry out.",
                },
                "customer_id": _CUSTOMER_ID,
                "params": {
                    "type": "object",
                    "description": (
                        "Parameters of the chosen action. issue_refund needs charge_id and "
                        "reason. change_plan needs target_tier and takes billing_cycle. "
                        "cancel_subscription needs reason. Every other action takes {}."
                    ),
                    "properties": {
                        "charge_id": {
                            "type": "string",
                            "description": (
                                "issue_refund: id of the charge to refund, taken from "
                                "get_subscription, for example ch_80012."
                            ),
                        },
                        "reason": {
                            "type": "string",
                            "minLength": 3,
                            "maxLength": 500,
                            "description": (
                                "issue_refund and cancel_subscription: the customer's "
                                "reason in one sentence."
                            ),
                        },
                        "target_tier": {
                            "type": "string",
                            "enum": [Tier.FREE.value, Tier.PRO.value],
                            "description": (
                                "change_plan: the plan to move to. Moving to Enterprise goes "
                                "through sales: use escalate_to_human with category sales."
                            ),
                        },
                        "billing_cycle": {
                            "type": "string",
                            "enum": list(get_args(BillingCycle)),
                            "description": (
                                "change_plan with target_tier pro: the billing cycle to move "
                                "to. Defaults to monthly when upgrading from Free."
                            ),
                        },
                    },
                    "additionalProperties": False,
                },
            },
            required=["action", "customer_id", "params"],
        ),
    ),
    ToolSpec(
        name=ESCALATE_TO_HUMAN,
        description=(
            "Hand the case to a human by opening a support ticket. Use it when the customer "
            "asks for a person, when a tool result recommends escalation, when identity "
            "verification is locked, for security incidents, for anything the policies do "
            "not cover, and for sales conversations such as moving to Enterprise. No "
            "verification is needed. Write the summary for the person who picks it up: what "
            "the customer wants, what you checked, and what is still open. Returns "
            "ticket_id, queue, priority, and first_response_target. Give the customer the "
            "ticket id and the response target. Security issues always go to the security "
            "queue at high priority or above, and Enterprise customers go to their CSM."
        ),
        input_schema=_closed_object(
            {
                "reason": {
                    "type": "string",
                    "description": "Why a human is needed, in one sentence.",
                    "minLength": 3,
                    "maxLength": 500,
                },
                "summary": {
                    "type": "string",
                    "description": "Two or three sentences of context for the human agent.",
                    "minLength": 3,
                    "maxLength": 4000,
                },
                "priority": {
                    "type": "string",
                    "enum": list(get_args(Priority)),
                    "description": "Defaults to normal. Use urgent only for outages.",
                },
                "category": {
                    "type": "string",
                    "enum": list(get_args(Category)),
                    "description": "Routes the ticket to the right queue.",
                },
            },
            required=["reason", "summary"],
        ),
    ),
)

TOOL_NAMES: tuple[str, ...] = tuple(spec.name for spec in TOOL_SPECS)
