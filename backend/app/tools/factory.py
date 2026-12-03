"""Composition helper: the one call the container needs to get a working tool registry."""

from __future__ import annotations

from app.core.clock import utc_now

from .crm import Clock, MockCrm
from .registry import CrmToolRegistry
from .settings import ToolsSettings


def build_tool_registry(
    settings: ToolsSettings | None = None, clock: Clock | None = None
) -> CrmToolRegistry:
    """A registry over a freshly seeded mock CRM.

    settings default to the TOOLS_ environment variables. The clock drives every date in
    the CRM (seed data, confirmation expiry, receipts), so tests can pin or move time.
    """
    crm = MockCrm(clock or utc_now)
    return CrmToolRegistry(crm, settings or ToolsSettings())
