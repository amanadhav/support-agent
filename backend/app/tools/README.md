# Tools

The tool layer the agent chains: verify identity, read the subscription and the contract,
pull tier-specific guidance, and carry out a simulated account action. It implements the
`ToolRegistry` protocol from `app/contracts/interfaces.py` on top of an in-memory mock CRM.

Safety lives here, in code. The model chooses which tool to call and in what order, but it
cannot talk its way past a gate: every check below reads session state or CRM state, never
anything the model wrote.

## Pipeline

`CrmToolRegistry.execute()` runs every call through the same steps and never raises for a
tool-level problem. Cancellation is the only thing that passes through.

| Step | Outcome when it stops the call |
|---|---|
| 1. Unknown tool | `error` `UNKNOWN_TOOL` |
| 2. Input validation (one pydantic model per tool) | `error` `INVALID_INPUT`, naming the field and the fix |
| 3. Gates (identity, customer match, PIN level) | `denied` |
| 4. Simulated latency (`TOOLS_LATENCY_MS` with jitter, plus chaos `tool_slow_ms`) | |
| 5. Attempts: chaos injection, per-attempt timeout, the tool, retries with backoff | `error` `UPSTREAM_ERROR` or `UPSTREAM_TIMEOUT`, `retryable: true` |
| 6. Result: `attempts` and `latency_ms` stamped | |

Side effects are applied to `ctx.session` and mirrored on the `ToolResult` (`customer`,
`proposed_action`, `action_outcome`, `ticket`, `retrieval`) so the orchestrator can emit the
matching events. `customer` is set only when the session's customer context changed.

A tool awaits only before it commits a change. A timeout, a retry, or an interruption can
therefore never leave a change half applied or apply it twice.

## Tools and gates

| Tool | Needs | Notes |
|---|---|---|
| `verify_identity` | nothing | Email match gives level `email`. Correct `pin_last2` gives level `pin`. |
| `get_subscription` | verified customer, matching `customer_id` | Fills `subscription_status`. |
| `get_contract_status` | verified customer, matching `customer_id` | Fills `contract_status`. |
| `search_tier_docs` | nothing | The verified tier wins over the tier the model asks for. |
| `execute_action` | verified customer, matching `customer_id`, level `pin` for sensitive actions | Two-phase, see below. |
| `escalate_to_human` | nothing | Opens a ticket and routes it. |

Sensitive actions that need level `pin`: `issue_refund`, `cancel_subscription`,
`change_plan`, `rotate_api_key`, `unlock_account`. `reset_password` and `extend_trial` need
only the email, following the canonical identity policy.

Identity rules worth knowing:

* An unknown email answers `ok` with `verified: false` and the same wording whether or not
  a PIN was sent.
* A wrong PIN grants nothing and is `denied` with `PIN_INCORRECT` and the attempts left.
* Three wrong PINs lock PIN verification for the session (`VERIFICATION_LOCKED`). The count
  never resets within a session, so verifying one account does not buy more guesses at
  another. Email-level access keeps working.
* Verifying a different customer drops any pending action.

## Error codes

| Code | Status | Meaning |
|---|---|---|
| `UNKNOWN_TOOL`, `INVALID_INPUT` | error | The call never reached a tool. |
| `NOT_VERIFIED`, `CUSTOMER_MISMATCH` | denied | Identity gate. |
| `PIN_REQUIRED`, `PIN_INCORRECT`, `VERIFICATION_LOCKED` | denied | PIN step-up. |
| `NOT_ELIGIBLE` | denied | Policy refused. `escalation_recommended` says whether a human can help. |
| `CONFIRMATION_REQUIRED`, `CONFIRMATION_EXPIRED` | denied | Two-phase confirmation. |
| `RETRIEVAL_UNAVAILABLE` | error | No retriever, or it raised `RetrievalError`. Not retried here. |
| `UPSTREAM_ERROR`, `UPSTREAM_TIMEOUT` | error | Transient. Retried up to `TOOLS_MAX_RETRIES`. |
| `INTERNAL_ERROR` | error | A bug inside a tool, logged and contained. Not retried. |

## Actions: policy, then confirmation

`policy.py` is a pure function from (customer record, request, now) to a decision.
`Eligible` carries the one-sentence summary, the terms the customer agrees to, and a typed
effect. `Ineligible` carries the reason and whether to escalate. `fulfilment.py` applies an
effect to the CRM and builds the receipt.

| Action | Eligible when | Otherwise |
|---|---|---|
| `issue_refund` | Pro charge within 30 days, or a charge billing flagged as duplicate within 90 days | Enterprise: escalate to the CSM. Pro annual after 30 days: escalate with a prorated estimate. Failed, refunded, unknown, or old monthly charges: refused. |
| `extend_trial` | Trial active or expired at most 30 days ago, extension not used | Refused. Never a second extension. |
| `change_plan` | Free to Pro and monthly to annual (immediate, prorated). Annual to monthly and Pro to Free (at next renewal) | Enterprise and cancelled plans: escalate. Past due: refused until paid. |
| `cancel_subscription` | Pro: access until the end of the paid period, no partial refund | Enterprise: escalate to the CSM with the notice deadline. Free: nothing to cancel. |
| `reset_password` | Always | |
| `rotate_api_key` | Pro and Enterprise | Free: refused. |
| `unlock_account` | The account is locked right now | Refused, with a pointer to a password reset. |

Confirmation rules:

1. The first eligible call stores a `PendingAction` on the session (summary with amounts,
   `proposed_turn`, expiry after `TOOLS_CONFIRMATION_TTL_S`) and returns
   `needs_confirmation`. Nothing has changed.
2. The change is applied only by a later call for the same request, either with
   `ctx.turn_index` greater than `proposed_turn` or with `ctx.confirmed_action_id` equal to
   the pending action id. A repeat in the same turn is `CONFIRMATION_REQUIRED`.
3. "The same request" means the same action, customer, and material params (`charge_id`,
   `target_tier`, `billing_cycle`). Free-text reasons do not count. Anything else is a new
   proposal that replaces the pending one.
4. At confirmation, eligibility and terms are evaluated again. If the account changed the
   result is `NOT_ELIGIBLE` with a `failed` outcome. If the amounts changed, the new terms
   are proposed instead of executed.
5. An expired proposal yields `CONFIRMATION_EXPIRED` and an `expired` outcome.
6. `cancel_pending(session)` drops the proposal when the customer declines.

## Mock CRM

`MockCrm` holds the six demo customers. `seed.py` computes every date as an offset from the
injected clock at construction or `reset()`, so "charged 3 days ago" is true whenever the
conversation starts. State is mutable per instance, and the registry keeps one instance per
session (created on first use, at most 500, least recently used dropped first), so one
conversation's refund or cancellation never shows up in another. `demo_accounts()` describes the seeded
scenarios for the UI. `simulate_lockout()` is a demo and test hook for `unlock_account`,
because no seeded customer is locked out.

## Chaos

`ChaosFlags` on the `ToolContext` drive failure injection. `tool_failure: once` fails the
first attempt of each matching call, so the built-in retry recovers and `attempts` is 2.
`always` fails every attempt, ending in a retryable `error`. `tool_failure_target` limits
either mode to one tool name. `tool_slow_ms` adds latency to every call without failing it.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `TOOLS_LATENCY_MS` | 250 | Simulated upstream latency per call. 0 disables it. |
| `TOOLS_LATENCY_JITTER` | 0.3 | Fraction the latency varies by, in both directions. |
| `TOOLS_MAX_RETRIES` | 2 | Retries after the first attempt for transient failures. |
| `TOOLS_RETRY_BACKOFF_MS` | 200 | Backoff before the first retry. Doubles per retry. |
| `TOOLS_RETRY_BACKOFF_MAX_MS` | 2000 | Backoff cap. |
| `TOOLS_ATTEMPT_TIMEOUT_MS` | 10000 | Budget for one attempt. 0 disables the timeout. |
| `TOOLS_CONFIRMATION_TTL_S` | 600 | How long a proposed action waits for confirmation. |
| `TOOLS_DOCS_TOP_K` | 4 | Passages `search_tier_docs` returns. |
| `TOOLS_DOCS_PASSAGE_CHARS` | 600 | Characters of each passage handed to the model. |

## Wiring

```python
from app.tools import build_tool_registry

registry = build_tool_registry()  # settings from TOOLS_*, real clock
registry.specs(session)  # tool definitions for the model
await registry.execute(name, tool_input, ctx)
registry.cancel_pending(session)  # the customer pressed Cancel
registry.demo_accounts()  # for GET /api/config
```
