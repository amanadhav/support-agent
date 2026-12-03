"""The escalate_to_human tool: open a ticket and route it to the right queue."""

from __future__ import annotations

from app.contracts.domain import Tier
from app.contracts.interfaces import ToolContext, ToolResult

from . import facts
from .deps import ToolDeps
from .inputs import Category, EscalateInput
from .records import Priority
from .results import ok

DEFAULT_QUEUE = "tier2"
CSM_QUEUE = "csm"
SECURITY_QUEUE = "security"
QUEUE_BY_CATEGORY: dict[Category, str] = {
    "billing": "billing",
    "technical": "technical",
    "security": SECURITY_QUEUE,
    "account": DEFAULT_QUEUE,
    "sales": "sales",
}
_PRIORITY_ORDER: tuple[Priority, ...] = ("low", "normal", "high", "urgent")


def route(category: Category | None, tier: Tier | None) -> str:
    """Security always goes to the security queue. Enterprise otherwise goes to its CSM."""
    if category == "security":
        return SECURITY_QUEUE
    if tier is Tier.ENTERPRISE:
        return CSM_QUEUE
    return QUEUE_BY_CATEGORY.get(category, DEFAULT_QUEUE) if category else DEFAULT_QUEUE


def effective_priority(requested: Priority | None, category: Category | None) -> Priority:
    """The requested priority, raised to at least high for security issues."""
    priority: Priority = requested or "normal"
    if category == "security" and _PRIORITY_ORDER.index(priority) < _PRIORITY_ORDER.index("high"):
        return "high"
    return priority


def first_response_target(tier: Tier | None) -> str:
    """An unverified customer gets the slowest promise, the only one that is safe to make."""
    return facts.FIRST_RESPONSE_TARGET[tier or Tier.FREE]


async def escalate_to_human(call: EscalateInput, ctx: ToolContext, deps: ToolDeps) -> ToolResult:
    customer = ctx.session.customer
    tier = customer.tier if customer is not None else None
    await ctx.progress("Routing to the right team", 0.6)

    ticket = deps.crm.open_ticket(
        reason=call.reason,
        summary=call.summary,
        priority=effective_priority(call.priority, call.category),
        queue=route(call.category, tier),
        customer_id=customer.customer_id if customer is not None else None,
    )
    ctx.session.tickets.append(ticket)
    target = first_response_target(tier)
    return ok(
        {
            "ticket_id": ticket.ticket_id,
            "queue": ticket.queue,
            "priority": ticket.priority,
            "first_response_target": target,
            "message": (
                f"Ticket {ticket.ticket_id} is open with the {ticket.queue} team. Target "
                f"first response: {target}. Give the customer the ticket id."
            ),
        },
        ticket=ticket,
    )
