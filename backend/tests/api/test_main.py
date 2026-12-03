from __future__ import annotations

import httpx
import pytest

from app.core.errors import ConfigurationError
from app.main import app


@pytest.fixture(autouse=True)
def keep_logging_untouched(monkeypatch: pytest.MonkeyPatch) -> None:
    """The lifespan configures process-wide logging: leave that to its own tests."""
    monkeypatch.setattr("app.main.configure_logging", lambda level: None)


async def test_lifespan_builds_the_container_and_serves_the_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("APP_RUNNER", "fixture")

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.get("/api/health")

    assert response.status_code == 200
    assert response.json()["checks"]["runner"]["detail"] == "fixture"


async def test_agent_runner_fails_startup_with_a_clear_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_RUNNER", "agent")

    with pytest.raises(ConfigurationError, match="APP_RUNNER=agent"):
        async with app.router.lifespan_context(app):
            pass
