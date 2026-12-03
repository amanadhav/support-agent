"""Application factory for the HTTP API."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .error_handlers import install_error_handlers
from .middleware import REQUEST_ID_HEADER, RequestContextMiddleware, UnhandledErrorMiddleware
from .routes import build_routers

if TYPE_CHECKING:
    # Type only: the API depends on the shape of the container, never on the concrete
    # modules the composition root imports.
    from app.container import Container


def create_app(container: Container) -> FastAPI:
    """Build the API around an already wired container.

    Routes cover the REST half of docs/CONTRACT.md. Anything else, such as the voice
    WebSocket, plugs in through `container.extra_routers` without touching this package.
    """
    settings = container.settings
    app = FastAPI(
        title="Nimbus Support Agent",
        version=settings.version,
        description="Streaming chat, sessions, traces, and chaos controls. "
        "See docs/CONTRACT.md for the event protocol.",
    )

    # The middleware added last runs first. Resulting order, outermost first: request
    # context (id and access log for everything), CORS, then the error net, so even an
    # unexpected 500 carries CORS headers and the request id.
    app.add_middleware(UnhandledErrorMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["*"],
        expose_headers=[REQUEST_ID_HEADER],
    )
    app.add_middleware(RequestContextMiddleware)
    install_error_handlers(app)

    for router in (*build_routers(container), *container.extra_routers):
        app.include_router(router)
    return app
