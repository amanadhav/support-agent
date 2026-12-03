"""escalate_to_human: tickets, queue routing, priority, and first-response targets."""

from __future__ import annotations

import re
from typing import Any

import pytest

from app.contracts.domain import Ticket, Tier
from app.tools.escalation import effective_priority, first_response_target, route

from .support import Harness

REQUEST = {"reason": "Customer asked for a person", "summary": "Wants to talk about invoices."}


async def test_opens_a_ticket_without_any_identity(h: Harness) -> None:
    result = await h.call("escalate_to_human", REQUEST)

    assert result.status == "ok" and result.attempts == 1
    ticket = result.ticket
    assert isinstance(ticket, Ticket)
    assert re.fullmatch(r"NIM-[0-9]{5}", ticket.ticket_id)
    assert (ticket.reason, ticket.summary) == (REQUEST["reason"], REQUEST["summary"])
    assert (ticket.queue, ticket.priority) == ("tier2", "normal")
    assert ticket.created_at == h.clock.now
    assert result.data["ticket_id"] == ticket.ticket_id
    assert result.data["queue"] == "tier2"
    assert result.data["priority"] == "normal"
    assert result.data["first_response_target"] == "2 business days"
    assert ticket.ticket_id in result.data["message"]
    # Applied to the session, mirrored on the result, and visible to the human queue.
    assert h.session.tickets == [ticket]
    (queued,) = h.crm.tickets()
    assert queued.ticket == ticket and queued.customer_id is None
    assert h.progress.messages == ["Opening a support ticket", "Routing to the right team"]


@pytest.mark.parametrize(
    ("customer_id", "queue", "target"),
    [
        ("cus_alice", "csm", "1 hour"),
        ("cus_erin", "csm", "1 hour"),
        ("cus_bob", "billing", "8 business hours"),
        ("cus_carol", "billing", "2 business days"),
    ],
)
async def test_tier_sets_the_queue_and_the_response_target(
    h: Harness, customer_id: str, queue: str, target: str
) -> None:
    await h.verify(customer_id)

    result = await h.call("escalate_to_human", {**REQUEST, "category": "billing"})

    assert result.data["queue"] == queue
    assert result.data["first_response_target"] == target
    assert h.crm.tickets()[0].customer_id == customer_id


@pytest.mark.parametrize(
    ("category", "tier", "queue"),
    [
        (None, None, "tier2"),
        ("account", None, "tier2"),
        ("billing", Tier.FREE, "billing"),
        ("technical", Tier.PRO, "technical"),
        ("sales", Tier.PRO, "sales"),
        ("security", None, "security"),
        ("security", Tier.PRO, "security"),
        # Security outranks the CSM route, every other Enterprise case goes to the CSM.
        ("security", Tier.ENTERPRISE, "security"),
        (None, Tier.ENTERPRISE, "csm"),
        ("billing", Tier.ENTERPRISE, "csm"),
        ("sales", Tier.ENTERPRISE, "csm"),
    ],
)
def test_routing(category: Any, tier: Tier | None, queue: str) -> None:
    assert route(category, tier) == queue


@pytest.mark.parametrize(
    ("requested", "category", "expected"),
    [
        (None, None, "normal"),
        ("low", "billing", "low"),
        ("urgent", "technical", "urgent"),
        (None, "security", "high"),
        ("low", "security", "high"),
        ("normal", "security", "high"),
        ("high", "security", "high"),
        ("urgent", "security", "urgent"),
    ],
)
def test_priority(requested: Any, category: Any, expected: str) -> None:
    assert effective_priority(requested, category) == expected


def test_first_response_targets_match_the_canonical_facts() -> None:
    assert first_response_target(Tier.ENTERPRISE) == "1 hour"
    assert first_response_target(Tier.PRO) == "8 business hours"
    assert first_response_target(Tier.FREE) == "2 business days"
    assert first_response_target(None) == "2 business days"


async def test_security_issues_go_to_the_security_queue_at_high_priority(h: Harness) -> None:
    await h.verify("cus_alice")

    result = await h.call(
        "escalate_to_human",
        {
            "reason": "Possible account takeover",
            "summary": "Customer reports sign-ins they do not recognise.",
            "category": "security",
            "priority": "low",
        },
    )

    assert (result.ticket.queue, result.ticket.priority) == ("security", "high")
    assert result.data["first_response_target"] == "1 hour"


async def test_each_escalation_gets_its_own_ticket(h: Harness) -> None:
    first = await h.call("escalate_to_human", REQUEST)
    second = await h.call("escalate_to_human", {**REQUEST, "priority": "urgent"})

    assert first.ticket.ticket_id != second.ticket.ticket_id
    assert [t.ticket_id for t in h.session.tickets] == [
        first.ticket.ticket_id,
        second.ticket.ticket_id,
    ]
    assert second.ticket.priority == "urgent"
