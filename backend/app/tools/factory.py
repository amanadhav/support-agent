"""Composition helper: the one call the container needs to get a working tool registry."""

from __future__ import annotations

from app.core.clock import utc_now

from .crm import Clock, MockCrm
from .registry import DEFAULT_MAX_SESSIONS, CrmToolRegistry
from .settings import ToolsSettings


def build_tool_registry(
    settings: ToolsSettings | None = None,
    clock: Clock | None = None,
    *,
    max_sessions: int = DEFAULT_MAX_SESSIONS,
) -> CrmToolRegistry:
    """A registry that gives every conversation its own freshly seeded mock CRM.

    settings default to the TOOLS_ environment variables. The clock drives every date in
    the CRM (seed data, confirmation expiry, receipts), so tests can pin or move time.
    """
    now = clock or utc_now
    return CrmToolRegistry(
        lambda: MockCrm(now), settings or ToolsSettings(), max_sessions=max_sessions
    )
