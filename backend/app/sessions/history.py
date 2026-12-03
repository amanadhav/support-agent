"""Helpers over the model-facing history and the transcript of a session.

`trim_history`, `drop_dangling_tool_use`, `truncate_to_heard`, `cut_at_heard`, and
`to_snapshot` are pure: they never change their arguments. `record_interrupted_reply` and
`apply_late_interruption` update the state they are given, which the caller then saves.
`interrupt_finished_reply` does the same for a stored session, under its lock.

Providers reject a history in which a tool_use block has no matching tool_result in the
next message (or the reverse), so every helper here keeps those pairs together.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import TYPE_CHECKING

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

if TYPE_CHECKING:
    from app.contracts.interfaces import SessionStore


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


# What speech leaves out of a reply (see frontend/src/voice/speech-text.ts): citation
# markers, link targets, images, and fenced code. Masked before words are compared.
_UNSPOKEN = re.compile(
    r"```[\s\S]*?(?:```|$)"
    r"|!\[[^\]]*\]\([^)]*\)"
    r"|(?<=\])\([^)]*\)"
    r"|\[\d+(?:\s*[,-]\s*\d+)*\]"
)
_WORD = re.compile(r"[^\W_]+")

# Replaces the cut-off part of a reply in the model-facing history, so later turns know
# where the customer stopped listening.
LATE_INTERRUPTION_MARKER = "[The customer interrupted here and did not hear the rest.]"
NOTHING_HEARD_MARKER = "[The customer interrupted before hearing any of this reply.]"


def _spoken_words(text: str) -> list[re.Match[str]]:
    masked = _UNSPOKEN.sub(lambda match: " " * len(match.group()), text)
    return list(_WORD.finditer(masked))


def cut_at_heard(text: str, heard_text: str) -> str | None:
    """The part of `text` the customer heard, or None when `heard_text` does not fit it.

    Spoken text has markdown and citation markers removed, so the two are compared word by
    word, ignoring case, punctuation, and whitespace. `heard_text` fits when its words
    begin `text` (the last one may be cut mid-word) and it is shorter. The result is
    always a prefix of `text`: the client's words decide where to cut and are never
    stored. An empty `heard_text` gives an empty string.
    """
    heard = [match.group().casefold() for match in _spoken_words(heard_text)]
    words = _spoken_words(text)
    if not heard:
        return ""
    if len(heard) > len(words):
        return None
    said = [match.group().casefold() for match in words[: len(heard)]]
    last = len(heard) - 1
    if said[:last] != heard[:last] or not said[last].startswith(heard[last]):
        return None
    if len(heard) == len(words) and said[last] == heard[last]:
        return None  # the customer heard all of it: nothing to cut
    match = words[last]
    return text[: match.start() + len(heard[last])].rstrip()


def apply_late_interruption(
    state: SessionState, heard_text: str, *, turn_id: str | None = None
) -> DisplayMessage | None:
    """Cut the latest, already finished assistant reply down to what was heard.

    Used when a voice barge-in arrives after the turn completed. Only the reply that ends
    the transcript qualifies (and only the one of `turn_id` when given), and only when
    `heard_text` is a shorter prefix of it (see `cut_at_heard`). The transcript entry is
    truncated and marked interrupted; in the model-facing history the reply's text
    becomes the kept prefix followed by a marker, so tool call pairs are untouched.
    Returns the updated transcript entry, or None when nothing was changed.
    """
    if not state.transcript:
        return None
    reply = state.transcript[-1]
    if reply.role != "assistant" or (turn_id is not None and reply.turn_id != turn_id):
        return None
    kept = cut_at_heard(reply.text, heard_text)
    if kept is None or kept == reply.text:
        return None
    markers = {c.n for c in reply.citations if f"[{c.n}]" in reply.text}
    stored = reply.model_copy(
        update={
            "text": kept,
            "interrupted": True,
            "citations": [
                c
                for c in reply.citations
                if f"[{c.n}]" in kept or (c.n not in markers and kept.strip())
            ],
        }
    )
    state.transcript[-1] = stored
    note = f"{kept} {LATE_INTERRUPTION_MARKER}" if kept.strip() else NOTHING_HEARD_MARKER
    _replace_final_text(state.history, reply.text, note)
    return stored


def _replace_final_text(history: list[Message], text: str, replacement: str) -> None:
    """Rewrite the closing text of the last assistant message, which holds `text`."""
    if not history or history[-1].role != "assistant":
        return
    last = history[-1]
    content = list(last.content)
    for index in range(len(content) - 1, -1, -1):
        block = content[index]
        if isinstance(block, TextBlock) and block.text == text:
            content[index] = TextBlock(text=replacement)
            history[-1] = last.model_copy(update={"content": content})
            return


async def interrupt_finished_reply(
    store: SessionStore, session_id: str, heard_text: str, *, turn_id: str | None = None
) -> bool:
    """Apply `apply_late_interruption` to a stored session and save it. True when applied.

    Without `turn_id` the target is fixed before waiting for the lock, so a turn that
    starts and finishes meanwhile is never cut by an interrupt meant for its predecessor.
    """
    if turn_id is None:
        state = await store.get(session_id)
        if state is None or not state.transcript:
            return False
        turn_id = state.transcript[-1].turn_id
    async with store.lock(session_id):
        state = await store.get(session_id)
        if state is None or apply_late_interruption(state, heard_text, turn_id=turn_id) is None:
            return False
        await store.save(state)
        return True


def to_snapshot(state: SessionState) -> SessionSnapshot:
    """Project server-side state onto what the UI may see: no history, no summary."""
    return SessionSnapshot.model_validate(
        state.model_dump(include=set(SessionSnapshot.model_fields))
    )
