"""Helpers over the model-facing history and the transcript of a session.

`trim_history`, `drop_dangling_tool_use`, `truncate_to_heard`, and `to_snapshot` are pure:
they never change their arguments. `record_interrupted_reply` updates the state it is
given, which the caller then saves.

Providers reject a history in which a tool_use block has no matching tool_result in the
next message (or the reverse), so every helper here keeps those pairs together.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from app.contracts.api import SessionSnapshot
from app.contracts.domain import (
    ContentBlock,
    DisplayMessage,
    Message,
    SessionState,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
)


def is_turn_start(message: Message) -> bool:
    """True for a user message without tool results: the only safe place to cut history."""
    return message.role == "user" and not any(
        isinstance(block, ToolResultBlock) for block in message.content
    )


def message_chars(message: Message) -> int:
    """Approximate size of a message as the model sees it."""
    return sum(_block_chars(block) for block in message.content)


def _block_chars(block: ContentBlock) -> int:
    if isinstance(block, TextBlock):
        return len(block.text)
    if isinstance(block, ToolResultBlock):
        return len(block.content)
    if isinstance(block, ToolUseBlock):
        return len(block.name) + len(json.dumps(block.input, default=str))
    return len(json.dumps(block.data, default=str))


def trim_history(history: Sequence[Message], max_messages: int, max_chars: int) -> list[Message]:
    """Return the newest part of `history` that fits both limits.

    The window always begins at a turn start (see `is_turn_start`), so a tool_use is never
    separated from its tool_result and the model never sees an answer without its
    question. The newest exchange is kept whole even when it alone exceeds a limit: the
    limits are a budget for older context, not a reason to corrupt the current turn.
    """
    start: int | None = None
    chars = 0
    for index in range(len(history) - 1, -1, -1):
        chars += message_chars(history[index])
        if not is_turn_start(history[index]):
            continue
        fits = len(history) - index <= max_messages and chars <= max_chars
        if start is not None and not fits:
            break
        start = index
    return list(history) if start is None else list(history[start:])


def drop_dangling_tool_use(history: Sequence[Message]) -> list[Message]:
    """Remove tool calls that never received a result, for example after an interruption.

    An assistant message with an unanswered tool_use keeps its text and its answered
    calls. Provider-specific opaque blocks in that message are dropped with the call they
    belonged to, and a message left with no content is removed altogether.
    """
    repaired: list[Message] = []
    for index, message in enumerate(history):
        calls = {block.id for block in message.content if isinstance(block, ToolUseBlock)}
        if message.role != "assistant" or not calls:
            repaired.append(message)
            continue
        answered = _answered_ids(history[index + 1]) if index + 1 < len(history) else set()
        if calls <= answered:
            repaired.append(message)
            continue
        kept = [block for block in message.content if _survives_repair(block, answered)]
        if kept:
            repaired.append(message.model_copy(update={"content": kept}))
    return repaired


def _answered_ids(message: Message) -> set[str]:
    if message.role != "user":
        return set()
    return {block.tool_use_id for block in message.content if isinstance(block, ToolResultBlock)}


def _survives_repair(block: ContentBlock, answered: set[str]) -> bool:
    if isinstance(block, TextBlock):
        return bool(block.text.strip())
    return isinstance(block, ToolUseBlock) and block.id in answered


def truncate_to_heard(text: str, heard_text: str | None) -> str:
    """Cut a reply down to what the customer saw or heard before interrupting.

    `heard_text` is reported by the client, so it only decides where to cut and is never
    stored itself: the result is always a prefix of the reply the server generated.
    Otherwise a client could plant words in the assistant's mouth for later turns. When
    the client normalised the text (voice strips markdown), cutting at the same length is
    a close approximation of how far the customer got.
    """
    if heard_text is None:
        return text
    return text[: len(heard_text)]


def record_interrupted_reply(
    state: SessionState, reply: DisplayMessage, *, heard_text: str | None = None
) -> DisplayMessage:
    """Store an assistant reply that was cut short. Returns the transcript entry.

    `reply` carries the text generated so far. It is truncated to `heard_text` when given,
    marked interrupted, and appended to the transcript, with only the citations whose
    marker survived the cut. The model-facing history is repaired with
    `drop_dangling_tool_use` and receives the kept text, unless nothing was heard: an
    empty assistant message is not valid history.
    """
    kept = truncate_to_heard(reply.text, heard_text)
    stored = reply.model_copy(
        update={
            "text": kept,
            "interrupted": True,
            "citations": [c for c in reply.citations if f"[{c.n}]" in kept],
        }
    )
    state.history = drop_dangling_tool_use(state.history)
    if kept.strip():
        _append_assistant_text(state.history, kept)
    state.transcript.append(stored)
    return stored


def _append_assistant_text(history: list[Message], text: str) -> None:
    block = TextBlock(text=text)
    if history and history[-1].role == "assistant":
        # Keep roles alternating: extend the assistant message the repair left behind.
        last = history[-1]
        history[-1] = last.model_copy(update={"content": [*last.content, block]})
    else:
        history.append(Message(role="assistant", content=[block]))


def to_snapshot(state: SessionState) -> SessionSnapshot:
    """Project server-side state onto what the UI may see: no history, no summary."""
    return SessionSnapshot.model_validate(
        state.model_dump(include=set(SessionSnapshot.model_fields))
    )
