"""Formatting helpers for money and dates in tool output, summaries, and receipts."""

from __future__ import annotations

from datetime import datetime


def usd(cents: int) -> str:
    """58800 -> "$588.00", for sentences read by the customer."""
    return f"${cents / 100:,.2f}"


def dollars(cents: int) -> float:
    """58800 -> 588.0, for JSON fields."""
    return round(cents / 100, 2)


def iso_date(moment: datetime) -> str:
    return moment.date().isoformat()


def long_date(moment: datetime) -> str:
    """Format as "December 9, 2026". Built by hand because %-d is not portable."""
    return f"{moment:%B} {moment.day}, {moment.year}"


def days_between(earlier: datetime, later: datetime) -> int:
    """Whole calendar days from earlier to later. Negative when later is before earlier."""
    return (later.date() - earlier.date()).days


def trim_text(text: str, limit: int) -> str:
    """Collapse whitespace and cut at a word boundary, marking the cut with an ellipsis."""
    flat = " ".join(text.split())
    if len(flat) <= limit:
        return flat
    cut = flat[:limit].rsplit(" ", 1)[0].rstrip(" ,;:")
    return f"{cut or flat[:limit]}..."
