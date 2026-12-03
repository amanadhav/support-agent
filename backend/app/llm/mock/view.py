"""A read-only view of an LLMRequest for the mock model's rules.

Rules decide what the mock does by looking at the request only: system prompt, context
block, messages, and the tools on offer. This module turns the raw request into the
questions rules actually ask (what did the customer just say, which tools already ran in
this turn and what did they return, is anybody verified, which passages were retrieved).

The context block is free text written by the agent module, so it is read tolerantly.
What the view looks for, wherever it appears:

* `customer_id: cus_123` (also `customer id = ...`) for the verified customer, and
  `tier: pro` next to it. Placeholders such as `none` or `unknown` mean nobody is verified.
* `channel: voice` for spoken turns.
* Numbered passages. A passage starts with `[n]` at the start of a line and runs to the
  next marker, the next line that starts with `<` (a closing tag), or the end. When it has
  more than one line the first is its heading:

      [1] Refund policy > Duplicate charges
      Duplicate charges are refunded in full within 5 business days.

Tool results are read as the JSON produced by `ToolResult.to_model_content()`: a `status`
field, the tool's data, and an `error` object with `code` and `message` when it failed.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import cached_property
from typing import Any

from app.contracts.domain import Message, TextBlock, ToolResultBlock, ToolUseBlock
from app.contracts.llm import LLMRequest

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_TWO_DIGITS = re.compile(r"(?<![\w@.#-])(\d{2})(?![\w@.-])")
_PIN_WORDS = re.compile(r"\b(?:pin|digits|code)\b", re.IGNORECASE)
_CUSTOMER_ID = re.compile(r"customer[_ ]id\W{1,4}([A-Za-z0-9][A-Za-z0-9_-]*)", re.IGNORECASE)
_TIER = re.compile(r"\btier\W{1,4}(free|pro|enterprise)\b", re.IGNORECASE)
_VOICE = re.compile(r"\bchannel\W{1,4}voice\b", re.IGNORECASE)
_PASSAGE_MARKER = re.compile(r"^[ \t]*\[(\d+)\][ \t]*", re.MULTILINE)
_TAG_LINE = re.compile(r"^[ \t]*<", re.MULTILINE)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_NOBODY = frozenset({"none", "null", "unknown", "unverified", "not", "n", "na", "anonymous"})
_BARE_PIN_MAX_WORDS = 3
_MAX_SEARCH_DEPTH = 4


@dataclass(frozen=True)
class ToolOutcome:
    """One tool call of the conversation together with its result, once it has one."""

    call_id: str
    name: str
    input: dict[str, Any]
    data: dict[str, Any]  # parsed tool_result content, empty when unanswered or not JSON
    is_error: bool = False
    answered: bool = False

    @property
    def error(self) -> dict[str, Any]:
        error = self.data.get("error")
        return error if isinstance(error, dict) else {}

    @property
    def failed(self) -> bool:
        return self.is_error or self.data.get("status") == "error"

    @property
    def denied(self) -> bool:
        return self.data.get("status") == "denied"

    @property
    def needs_confirmation(self) -> bool:
        return self.data.get("status") == "needs_confirmation"

    @property
    def succeeded(self) -> bool:
        return self.answered and not self.failed and not self.denied

    def find(self, key: str) -> Any:
        """The first non-empty value stored under `key`, at the top level or nested.

        Tool results come from another module, so a field may sit at the top level or
        inside an object such as `customer` or `subscription`.
        """
        return _find(self.data, key, _MAX_SEARCH_DEPTH)

    def find_text(self, key: str) -> str | None:
        value = self.find(key)
        return value if isinstance(value, str) and value else None


@dataclass(frozen=True)
class Passage:
    """A numbered passage from the context block."""

    n: int
    title: str
    text: str

    @property
    def sentences(self) -> list[str]:
        return [part.strip() for part in _SENTENCE_END.split(self.text) if part.strip()]


class RequestView:
    def __init__(self, request: LLMRequest) -> None:
        self.request = request
        self.context = request.context or ""
        offered = request.tools if request.tool_choice != "none" else []
        self._schemas = {tool.name: tool.input_schema for tool in offered}
        start = _turn_start(request.messages)
        self._before = request.messages[:start]
        self._opening = request.messages[start] if start < len(request.messages) else None
        self._after = request.messages[start + 1 :]

    # ------------------------------------------------------------------ what was said

    @cached_property
    def user_text(self) -> str:
        """What the customer said to open the current turn."""
        return _text_of(self._opening) if self._opening is not None else ""

    @cached_property
    def earlier_user_texts(self) -> list[str]:
        """Earlier customer messages, oldest first."""
        texts = (_text_of(m) for m in self._before if m.role == "user")
        return [text for text in texts if text]

    @cached_property
    def voice(self) -> bool:
        return bool(_VOICE.search(self.context))

    # ------------------------------------------------------------------ tools

    def offers(self, name: str) -> bool:
        return name in self._schemas

    def accepts(self, tool: str, parameter: str) -> bool:
        """True when the offered tool's input schema declares `parameter`."""
        properties = self._schemas.get(tool, {}).get("properties")
        return isinstance(properties, dict) and parameter in properties

    @cached_property
    def turn(self) -> list[ToolOutcome]:
        """Tool calls made since the customer's message, oldest first."""
        return _outcomes(self._after)

    @cached_property
    def history(self) -> list[ToolOutcome]:
        """Tool calls from earlier turns, oldest first."""
        return _outcomes(self._before)

    @cached_property
    def fresh(self) -> list[ToolOutcome]:
        """Outcomes delivered by the last message, which the model has not reacted to yet."""
        if not self._after or self._after[-1].role != "user":
            return []
        answered = {
            block.tool_use_id
            for block in self._after[-1].content
            if isinstance(block, ToolResultBlock)
        }
        return [outcome for outcome in self.turn if outcome.call_id in answered]

    def called(self, name: str) -> bool:
        """True when the tool was already called in this turn."""
        return any(outcome.name == name for outcome in self.turn)

    def result_of(self, name: str) -> ToolOutcome | None:
        """The tool's latest answered call in this turn."""
        return next((o for o in reversed(self.turn) if o.name == name and o.answered), None)

    def latest(self, name: str) -> ToolOutcome | None:
        """The tool's latest successful call anywhere in the visible conversation."""
        everything = [*self.history, *self.turn]
        return next((o for o in reversed(everything) if o.name == name and o.succeeded), None)

    # ------------------------------------------------------------------ identity

    @cached_property
    def customer_id(self) -> str | None:
        """The verified customer, from the context block or a verification in the history."""
        match = _CUSTOMER_ID.search(self._facts)
        if match and match.group(1).lower() not in _NOBODY:
            return match.group(1)
        verified = self.latest("verify_identity")
        return verified.find_text("customer_id") if verified else None

    @cached_property
    def customer_name(self) -> str | None:
        verified = self.latest("verify_identity")
        return verified.find_text("name") if verified else None

    @cached_property
    def email_given(self) -> str | None:
        match = _EMAIL.search(self.user_text)
        return match.group(0) if match else None

    @cached_property
    def known_email(self) -> str | None:
        """An email from this message, an earlier verification, or earlier messages."""
        if self.email_given:
            return self.email_given
        for outcome in reversed([*self.history, *self.turn]):
            email = outcome.input.get("email")
            if outcome.name == "verify_identity" and isinstance(email, str) and email:
                return email
        for text in reversed(self.earlier_user_texts):
            match = _EMAIL.search(text)
            if match:
                return match.group(0)
        match = _EMAIL.search(self._facts)
        return match.group(0) if match else None

    @cached_property
    def pin_given(self) -> str | None:
        """Two PIN digits, when the message talks about a PIN or is little more than digits."""
        text = _EMAIL.sub(" ", self.user_text)
        match = _TWO_DIGITS.search(text)
        if match is None:
            return None
        bare = len(text.split()) <= _BARE_PIN_MAX_WORDS
        return match.group(1) if bare or _PIN_WORDS.search(text) else None

    @cached_property
    def tier(self) -> str | None:
        for name in ("get_subscription", "verify_identity"):
            outcome = self.latest(name)
            value = outcome.find_text("tier") if outcome else None
            if value:
                return value.lower()
        match = _TIER.search(self._facts)
        return match.group(1).lower() if match else None

    # ------------------------------------------------------------------ retrieval

    @cached_property
    def passages(self) -> list[Passage]:
        """Numbered passages of the context block, in the order they appear."""
        passages: list[Passage] = []
        for number, start, end in self._passage_spans:
            lines = [line.strip() for line in self.context[start:end].splitlines()]
            lines = [line for line in lines if line]
            if not lines:
                continue
            # A heading line followed by body lines, or a single line that is all body.
            title, body = (lines[0], " ".join(lines[1:])) if len(lines) > 1 else ("", lines[0])
            passages.append(Passage(n=number, title=title, text=body))
        return passages

    @cached_property
    def _passage_spans(self) -> list[tuple[int, int, int]]:
        """(number, body start, body end) of every passage in the context block."""
        markers = list(_PASSAGE_MARKER.finditer(self.context))
        spans: list[tuple[int, int, int]] = []
        for index, marker in enumerate(markers):
            end = markers[index + 1].start() if index + 1 < len(markers) else len(self.context)
            tag = _TAG_LINE.search(self.context, marker.end(), end)
            spans.append((int(marker.group(1)), marker.end(), tag.start() if tag else end))
        return spans

    @cached_property
    def _facts(self) -> str:
        """The context block without its passages.

        Passage text and headings mention tiers and may quote emails. Those must not be
        mistaken for facts about the customer.
        """
        parts: list[str] = []
        cursor = 0
        for _, start, end in self._passage_spans:
            parts.append(self.context[cursor:start])
            cursor = end
        parts.append(self.context[cursor:])
        return "\n".join(parts)


# ---------------------------------------------------------------------- helpers


def _turn_start(messages: list[Message]) -> int:
    """Index of the user message that opened the current turn."""
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if message.role == "user" and _text_of(message):
            return index
    return len(messages)


def _text_of(message: Message) -> str:
    parts = [block.text for block in message.content if isinstance(block, TextBlock)]
    return " ".join(part.strip() for part in parts if part.strip())


def _outcomes(messages: list[Message]) -> list[ToolOutcome]:
    """Pair every tool call in `messages` with its result."""
    results = {
        block.tool_use_id: block
        for message in messages
        if message.role == "user"
        for block in message.content
        if isinstance(block, ToolResultBlock)
    }
    outcomes: list[ToolOutcome] = []
    for message in messages:
        if message.role != "assistant":
            continue
        for block in message.content:
            if not isinstance(block, ToolUseBlock):
                continue
            result = results.get(block.id)
            outcomes.append(
                ToolOutcome(
                    call_id=block.id,
                    name=block.name,
                    input=block.input,
                    data=_parse(result.content) if result else {},
                    is_error=result.is_error if result else False,
                    answered=result is not None,
                )
            )
    return outcomes


def _parse(content: str) -> dict[str, Any]:
    try:
        value = json.loads(content)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _find(data: dict[str, Any], key: str, depth: int) -> Any:
    value = data.get(key)
    if value not in (None, "", [], {}):
        return value
    if depth <= 0:
        return None
    for nested in data.values():
        if isinstance(nested, dict):
            found = _find(nested, key, depth - 1)
            if found is not None:
                return found
    return None
