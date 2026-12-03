"""What every tool handler needs besides its input and the ToolContext."""

from __future__ import annotations

from dataclasses import dataclass

from .crm import MockCrm
from .pin_attempts import PinAttemptTracker
from .settings import ToolsSettings


@dataclass(frozen=True)
class ToolDeps:
    crm: MockCrm
    settings: ToolsSettings
    pins: PinAttemptTracker
