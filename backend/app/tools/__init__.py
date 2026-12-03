"""Tool layer: the mock CRM and the six tools the agent chains.

Safety lives here, in code. Every call is validated, gated on verified identity and PIN
level, and checked against policy before anything changes, and every change needs a
confirmation that arrives after the proposal. See app.tools.registry for the pipeline.
"""

from .actions import cancel_pending
from .crm import MockCrm
from .errors import ErrorCode
from .factory import build_tool_registry
from .registry import CrmToolRegistry
from .settings import ToolsSettings
from .specs import TOOL_NAMES, TOOL_SPECS

__all__ = [
    "TOOL_NAMES",
    "TOOL_SPECS",
    "CrmToolRegistry",
    "ErrorCode",
    "MockCrm",
    "ToolsSettings",
    "build_tool_registry",
    "cancel_pending",
]
