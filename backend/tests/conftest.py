"""Fixtures shared by every backend test package.

Nothing here is autouse: a test opts in by naming the fixture it needs. The application
fixtures run fully offline on the fixture runner with pacing switched off.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI

from app.api import create_app
from app.container import Container, build_container
from app.core.app_settings import AppSettings


@pytest.fixture
def app_settings(monkeypatch: pytest.MonkeyPatch) -> AppSettings:
    """Settings that ignore the developer's environment and .env files."""
    for name in list(os.environ):
        if name.upper().startswith("APP_"):
            monkeypatch.delenv(name)
    return AppSettings(_env_file=None, env="test", runner="fixture", fixture_speed=0)


@pytest.fixture
def container(app_settings: AppSettings) -> Container:
    return build_container(app_settings)


@pytest.fixture
def app(container: Container) -> FastAPI:
    return create_app(container)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """An HTTP client wired straight to the ASGI app: no sockets, no network."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
        yield http
