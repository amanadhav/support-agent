"""POST /api/chat/stream: one conversational turn as a stream of AgentEvent."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter

from app.contracts.api import ChatStreamRequest
from app.contracts.interfaces import TurnRequest
from app.core.errors import ChaosDisabled, ErrorResponse

from ..sse import EventStreamResponse, sse_events

if TYPE_CHECKING:
    from app.container import Container


def build_router(container: Container) -> APIRouter:
    router = APIRouter(prefix="/api/chat", tags=["chat"])
    runner, settings = container.runner, container.settings

    @router.post(
        "/stream",
        response_class=EventStreamResponse,
        responses={
            200: {
                "description": "Server-sent events. Each message is `event: <type>` and "
                "`data: <AgentEvent as JSON>`, ordered as described in docs/CONTRACT.md.",
                "content": {"text/event-stream": {"schema": {"type": "string"}}},
            },
            403: {"model": ErrorResponse, "description": "Chaos flags sent while disabled"},
        },
    )
    async def chat_stream(body: ChatStreamRequest) -> EventStreamResponse:
        """Run a turn and stream its events.

        A body that fails validation is answered with 422 before any stream starts. Once
        the stream is open every failure is reported in-band as an `error` event.
        Aborting the request interrupts the turn.
        """
        chaos = body.chaos
        if not settings.chaos_enabled:
            if chaos is not None and chaos.any_active():
                raise ChaosDisabled()
            chaos = None
        turn = TurnRequest(
            session_id=body.session_id,
            text=body.message,
            channel=body.channel,
            client_message_id=body.client_message_id,
            action_decision=body.action_decision,
            chaos=chaos,
        )
        return EventStreamResponse(sse_events(runner.run_turn(turn), settings.heartbeat_seconds))

    return router
