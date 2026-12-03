"""The contract is the one thing every module and the frontend agree on. Keep it honest."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.contracts.domain import ChaosFlags, Message, TextBlock, ToolResultBlock, ToolUseBlock
from app.contracts.events import EVENT_ADAPTER, VOICE_CLIENT_ADAPTER, MessageDelta, TurnCompleted
from app.contracts.interfaces import ToolResult
from app.contracts.llm import LLMError, LLMErrorKind, LLMUnavailable
from scripts.export_contracts import OUT_DIR, SCENARIOS, render_all

FIXTURES = sorted((OUT_DIR / "fixtures").glob("*.jsonl"))


def test_generated_artifacts_are_committed_and_current() -> None:
    for rel, expected in render_all().items():
        path = OUT_DIR / rel
        assert path.exists(), f"{rel} is missing: run python -m scripts.export_contracts"
        assert path.read_text(encoding="utf-8") == expected, f"{rel} is stale: re-run the export"


def test_every_scenario_has_a_fixture() -> None:
    assert {p.stem for p in FIXTURES} == set(SCENARIOS)


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.stem)
def test_fixture_streams_follow_the_ordering_contract(path: Path) -> None:
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    stream = [EVENT_ADAPTER.validate_json(line) for line in lines]

    assert stream[0].type == "session"
    assert stream[1].type == "turn.started"
    assert stream[-1].type == "turn.completed"
    assert isinstance(stream[-1], TurnCompleted)
    assert stream[-2].type == "trace"
    assert [e.seq for e in stream] == list(range(1, len(stream) + 1))
    assert all(a.ts <= b.ts for a, b in zip(stream, stream[1:], strict=False))
    assert sum(e.type == "message.completed" for e in stream) == 1

    completed = next(e for e in stream if e.type == "message.completed")
    streamed = "".join(e.text for e in stream if isinstance(e, MessageDelta))
    assert streamed == completed.message.text

    turn_ids = {e.turn_id for e in stream[1:]}
    assert len(turn_ids) == 1 and None not in turn_ids


def test_events_round_trip_through_json() -> None:
    for path in FIXTURES:
        for line in path.read_text(encoding="utf-8").splitlines():
            event = EVENT_ADAPTER.validate_json(line)
            assert json.loads(event.model_dump_json()) == json.loads(line)


def test_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValueError):
        EVENT_ADAPTER.validate_python({"type": "heartbeat", "surprise": 1})
    with pytest.raises(ValueError):
        EVENT_ADAPTER.validate_python({"type": "not.an.event"})


def test_voice_client_messages_parse() -> None:
    hello = VOICE_CLIENT_ADAPTER.validate_python({"type": "hello", "engine": "browser"})
    assert hello.type == "hello"
    stop = VOICE_CLIENT_ADAPTER.validate_python({"type": "interrupt", "heard_text": "Sure, I"})
    assert stop.type == "interrupt" and stop.reason == "barge_in"


def test_message_blocks_are_discriminated() -> None:
    message = Message.model_validate(
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "Checking."},
                {"type": "tool_use", "id": "tu_1", "name": "verify_identity", "input": {}},
            ],
        }
    )
    assert isinstance(message.content[0], TextBlock)
    assert isinstance(message.content[1], ToolUseBlock)
    reply = Message(role="user", content=[ToolResultBlock(tool_use_id="tu_1", content="{}")])
    assert reply.content[0].type == "tool_result"


def test_chaos_flags_default_to_inactive() -> None:
    assert not ChaosFlags().any_active()
    assert ChaosFlags(tool_failure="once").any_active()
    assert ChaosFlags(tool_slow_ms=500).any_active()


def test_tool_result_model_content_is_json() -> None:
    result = ToolResult(status="ok", data={"tier": "pro"})
    assert json.loads(result.to_model_content()) == {"status": "ok", "tier": "pro"}


def test_llm_errors_classify_retryability() -> None:
    assert LLMError(LLMErrorKind.RATE_LIMIT, "429").retryable
    assert LLMError(LLMErrorKind.TIMEOUT, "slow").retryable
    assert not LLMError(LLMErrorKind.AUTH, "bad key").retryable
    assert not LLMError(LLMErrorKind.REFUSAL, "no").retryable
    assert LLMUnavailable("down").last_kind is None
