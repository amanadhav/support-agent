"""Traces for the observability drawer: all of a session, or one turn."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter

from app.contracts.domain import Trace
from app.core.errors import ErrorResponse, TraceNotFound

from .common import SESSION_NOT_FOUND, ResourceId, require_session

if TYPE_CHECKING:
    from app.container import Container


def build_router(container: Container) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["traces"])
    sessions, traces = container.session_store, container.trace_store

    @router.get(
        "/sessions/{session_id}/traces", response_model=list[Trace], responses=SESSION_NOT_FOUND
    )
    async def session_traces(session_id: ResourceId) -> list[Trace]:
        """Every stored trace of the session, oldest first."""
        await require_session(sessions, session_id)
        return await traces.list_for_session(session_id)

    @router.get(
        "/traces/{turn_id}",
        response_model=Trace,
        responses={404: {"model": ErrorResponse, "description": "No trace for this turn"}},
    )
    async def turn_trace(turn_id: ResourceId) -> Trace:
        trace = await traces.get(turn_id)
        if trace is None:
            raise TraceNotFound(turn_id)
        return trace

    return router
