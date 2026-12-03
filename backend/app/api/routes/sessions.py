"""Session resources: create, read, delete, interrupt the running turn, set chaos flags."""

from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING

from fastapi import APIRouter, status

from app.contracts.api import InterruptRequest, InterruptResponse, SessionSnapshot
from app.contracts.domain import ChaosFlags
from app.core.errors import ChaosDisabled, ErrorResponse
from app.sessions import to_snapshot

from .common import SESSION_NOT_FOUND, ResourceId, require_session

if TYPE_CHECKING:
    from app.container import Container

logger = logging.getLogger(__name__)

# How long a delete waits for an interrupted turn to let go of the session.
_DELETE_LOCK_WAIT_SECONDS = 5.0


def build_router(container: Container) -> APIRouter:
    router = APIRouter(prefix="/api/sessions", tags=["sessions"])
    store, runner, settings = container.session_store, container.runner, container.settings

    @router.post("", response_model=SessionSnapshot, status_code=status.HTTP_201_CREATED)
    async def create_session() -> SessionSnapshot:
        return to_snapshot(await store.create())

    @router.get("/{session_id}", response_model=SessionSnapshot, responses=SESSION_NOT_FOUND)
    async def get_session(session_id: ResourceId) -> SessionSnapshot:
        """Enough to restore the UI after a reload. Reflects the last saved turn."""
        return to_snapshot(await require_session(store, session_id))

    @router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_session(session_id: ResourceId) -> None:
        """Forget a session. Idempotent: deleting an unknown session also answers 204.

        A running turn is interrupted first and the delete then waits for it to release
        the session, otherwise the turn would save the session again on its way out.
        """
        await runner.interrupt(session_id)
        async with AsyncExitStack() as stack:
            try:
                async with asyncio.timeout(_DELETE_LOCK_WAIT_SECONDS):
                    await stack.enter_async_context(store.lock(session_id))
            except TimeoutError:
                # The turn's client has stopped reading, so the turn cannot wind down.
                # Deleting now is still better than refusing: the worst case is that the
                # session reappears when that turn ends, and expires through its TTL.
                logger.warning(
                    "deleting a session whose turn did not stop in time",
                    extra={"session_id": session_id},
                )
            await store.delete(session_id)

    @router.post(
        "/{session_id}/interrupt", response_model=InterruptResponse, responses=SESSION_NOT_FOUND
    )
    async def interrupt(
        session_id: ResourceId, body: InterruptRequest | None = None
    ) -> InterruptResponse:
        """Stop the running turn. `interrupted` is false when no turn was running.

        The turn then finishes on its own stream with status `interrupted`. The stored
        reply is cut to `heard_text` when given.
        """
        await require_session(store, session_id)
        request = body or InterruptRequest()
        interrupted = await runner.interrupt(
            session_id, turn_id=request.turn_id, heard_text=request.heard_text
        )
        return InterruptResponse(interrupted=interrupted)

    @router.put(
        "/{session_id}/chaos",
        response_model=ChaosFlags,
        responses={
            **SESSION_NOT_FOUND,
            403: {"model": ErrorResponse, "description": "Chaos is disabled in settings"},
        },
    )
    async def set_chaos(session_id: ResourceId, flags: ChaosFlags) -> ChaosFlags:
        """Store failure injection flags for the next turn (every turn when sticky).

        Taken under the session lock: a turn works on its own copy of the session, so a
        write that raced with it would be lost when the turn saves. The call therefore
        returns once the running turn, if any, has finished.
        """
        if not settings.chaos_enabled:
            raise ChaosDisabled()
        async with store.lock(session_id):
            state = await require_session(store, session_id)
            state.chaos = flags
            await store.save(state)
        return flags

    return router
