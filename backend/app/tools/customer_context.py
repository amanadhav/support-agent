"""Keeps the session's CustomerContext in step with what the CRM just told a tool."""

from __future__ import annotations

from datetime import datetime

from app.contracts.domain import CustomerContext, SessionState

from .records import CustomerRecord


def refresh_customer(
    session: SessionState,
    record: CustomerRecord,
    now: datetime,
    *,
    subscription: bool = False,
    contract: bool = False,
) -> CustomerContext | None:
    """Update session.customer from the record and return it when something changed.

    The tier is always refreshed. A status is written when the caller just read it
    (subscription or contract), or when the session already knew it and it may have moved.
    Returning None for "no change" lets callers mirror only real side effects on the result.
    """
    current = session.customer
    if current is None or current.customer_id != record.customer_id:
        return None
    knows_subscription = subscription or current.subscription_status is not None
    knows_contract = contract or current.contract_status is not None
    updated = current.model_copy(
        update={
            "tier": record.tier,
            "subscription_status": (
                record.subscription_status(now) if knows_subscription else None
            ),
            "contract_status": record.contract_status() if knows_contract else None,
        }
    )
    if updated == current:
        return None
    session.customer = updated
    return updated
