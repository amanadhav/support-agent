"""Structured answers for the offline mock model.

The llm module's mock answers structured calls through responders keyed by purpose. This
module owns the "intent" and "verify" purposes, so it owns their offline answers too. The
composition root passes the llm module's registration hook in, which keeps app.agent free
of imports from app.llm.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.contracts.domain import TextBlock
from app.contracts.llm import LLMRequest

from .judges import classify_by_keywords
from .prompts import CUSTOMER_MESSAGE_MARKER

Responder = Callable[[LLMRequest], dict[str, Any]]
RegisterFn = Callable[[str, Responder], None]


def _prompt_text(request: LLMRequest) -> str:
    parts: list[str] = []
    for message in request.messages:
        if message.role == "user":
            parts.extend(b.text for b in message.content if isinstance(b, TextBlock))
    return "\n".join(parts)


def mock_intent(request: LLMRequest) -> dict[str, Any]:
    """Keyword-driven intent for the message after the customer marker."""
    prompt = _prompt_text(request)
    history, _, text = prompt.rpartition(CUSTOMER_MESSAGE_MARKER)
    previous = None
    for line in reversed(history.splitlines()):
        if line.startswith("user: "):
            previous = line.removeprefix("user: ")
            break
    return classify_by_keywords(text.strip() or prompt, previous).model_dump()


def mock_verify(request: LLMRequest) -> dict[str, Any]:
    """The mock model only says what the passages say, so its answers count as grounded."""
    return {"verdict": "grounded", "unsupported_claims": []}


def register_mock_responders(register: RegisterFn) -> None:
    """Register the agent's structured responders with the mock model's hook."""
    register("intent", mock_intent)
    register("verify", mock_verify)
