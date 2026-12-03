"""Session memory shared by the chat and voice channels.

Public API: import from this package, not from its submodules.
"""

from .factory import build_session_store
from .history import (
    drop_dangling_tool_use,
    is_turn_start,
    message_chars,
    record_interrupted_reply,
    to_snapshot,
    trim_history,
    truncate_to_heard,
)
from .memory import InMemorySessionStore
from .sqlite import SqliteSessionStore

__all__ = [
    "InMemorySessionStore",
    "SqliteSessionStore",
    "build_session_store",
    "drop_dangling_tool_use",
    "is_turn_start",
    "message_chars",
    "record_interrupted_reply",
    "to_snapshot",
    "trim_history",
    "truncate_to_heard",
]
