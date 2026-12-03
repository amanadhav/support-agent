"""Offline mock model: a deterministic provider driven by pluggable rules."""

from .provider import MockProvider
from .rules import DEFAULT_RULES, MockReply, MockToolCall, Rule
from .structured import StructuredRegistry, example_for, register_structured
from .view import RequestView

__all__ = [
    "DEFAULT_RULES",
    "MockProvider",
    "MockReply",
    "MockToolCall",
    "RequestView",
    "Rule",
    "StructuredRegistry",
    "example_for",
    "register_structured",
]
