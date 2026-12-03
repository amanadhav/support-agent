"""Structured output for the mock model.

Calls with a `response_schema` are answered by a responder chosen by `request.purpose`.
A module that owns a structured call registers its own:

    register_structured("intent", lambda request: {"category": "policy_question", ...})

Without a responder the mock builds the smallest value the JSON Schema accepts, so any
structured call succeeds offline even before its owner has registered anything.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.contracts.llm import LLMRequest

Responder = Callable[[LLMRequest], dict[str, Any]]

_MAX_DEPTH = 12
_STRING_FORMATS = {
    "date-time": "1970-01-01T00:00:00Z",
    "date": "1970-01-01",
    "time": "00:00:00",
    "email": "user@example.com",
    "uri": "https://example.com",
    "uuid": "00000000-0000-0000-0000-000000000000",
}


class StructuredRegistry:
    """Responders for structured calls, keyed by `request.purpose`."""

    def __init__(self) -> None:
        self._responders: dict[str, Responder] = {}

    def register(self, purpose: str, responder: Responder) -> None:
        self._responders[purpose] = responder

    def unregister(self, purpose: str) -> None:
        self._responders.pop(purpose, None)

    def respond(self, request: LLMRequest) -> Any:
        responder = self._responders.get(request.purpose)
        if responder is not None:
            return responder(request)
        return example_for(request.response_schema or {})


DEFAULT_REGISTRY = StructuredRegistry()


def register_structured(purpose: str, fn: Responder) -> None:
    """Answer structured calls with this purpose through `fn` in every default MockProvider."""
    DEFAULT_REGISTRY.register(purpose, fn)


def example_for(schema: dict[str, Any]) -> Any:
    """The smallest value that satisfies `schema`.

    Defaults, constants, and the first enum value are used where the schema has them.
    Objects get every declared property, strings and arrays are as short as allowed, and
    numbers sit at zero or at their lower bound.
    """
    return _example(schema, schema, 0)


def _example(node: Any, root: dict[str, Any], depth: int) -> Any:
    if not isinstance(node, dict) or depth > _MAX_DEPTH:
        return None
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        target: Any = root
        for key in ref[2:].split("/"):
            target = target.get(key, {}) if isinstance(target, dict) else {}
        return _example(target, root, depth + 1)
    if "default" in node:
        return node["default"]
    if "const" in node:
        return node["const"]
    if node.get("enum"):
        return node["enum"][0]
    for union in ("anyOf", "oneOf"):
        options = node.get(union)
        if isinstance(options, list) and options:
            concrete = [o for o in options if isinstance(o, dict) and o.get("type") != "null"]
            return _example((concrete or options)[0], root, depth + 1)
    parts = node.get("allOf")
    if isinstance(parts, list) and parts:
        merged: dict[str, Any] = {}
        for part in parts:
            value = _example(part, root, depth + 1)
            if not isinstance(value, dict):
                return value
            merged.update(value)
        return merged

    kind = node.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), "null")
    if kind == "object" or (kind is None and "properties" in node):
        properties = node.get("properties")
        properties = properties if isinstance(properties, dict) else {}
        return {name: _example(sub, root, depth + 1) for name, sub in properties.items()}
    if kind == "array":
        count = node.get("minItems", 0)
        return [_example(node.get("items", {}), root, depth + 1) for _ in range(count)]
    if kind == "string":
        if node.get("format") in _STRING_FORMATS:
            return _STRING_FORMATS[node["format"]]
        return "x" * node.get("minLength", 0)
    if kind in ("integer", "number"):
        return _number(node, integer=kind == "integer")
    if kind == "boolean":
        return False
    return None


def _number(node: dict[str, Any], *, integer: bool) -> int | float:
    value: int | float = 0
    if "minimum" in node:
        value = max(value, node["minimum"])
    if "exclusiveMinimum" in node and value <= node["exclusiveMinimum"]:
        value = node["exclusiveMinimum"] + 1
    if "maximum" in node:
        value = min(value, node["maximum"])
    if "exclusiveMaximum" in node and value >= node["exclusiveMaximum"]:
        value = node["exclusiveMaximum"] - 1
    return int(value) if integer else value
