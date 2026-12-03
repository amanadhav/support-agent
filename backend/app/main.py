"""ASGI entry point: `uvicorn app.main:app`.

Importing this module does nothing beyond defining `app`. Settings are read and the
container is built when the server starts, and the API created from that container is
mounted at the root of a thin outer application whose only job is to own the lifespan.
A configuration error therefore stops the server at startup with a clear message.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from starlette.applications import Starlette

from app.api import create_app
from app.container import build_container
from app.core.app_settings import AppSettings
from app.core.logging import configure_logging

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(shell: Starlette) -> AsyncIterator[None]:
    settings = AppSettings()
    configure_logging(settings.log_level)
    container = build_container(settings)
    shell.mount("", create_app(container))
    logger.info(
        "application started",
        extra={
            "env": settings.env,
            "version": settings.version,
            "runner": settings.runner,
            "session_backend": settings.session_backend,
        },
    )
    try:
        yield
    finally:
        shell.router.routes.clear()


app = Starlette(lifespan=lifespan)
