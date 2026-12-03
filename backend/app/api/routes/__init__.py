"""REST routes of docs/CONTRACT.md, one module per resource.

Every module exposes `build_router(container)`: handlers close over the container they
are built with, so there is no global state and a test can serve any container it likes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter

from . import chat, health, sessions, traces

if TYPE_CHECKING:
    from app.container import Container


def build_routers(container: Container) -> list[APIRouter]:
    return [
        health.build_router(container),
        sessions.build_router(container),
        chat.build_router(container),
        traces.build_router(container),
    ]
