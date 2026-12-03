from __future__ import annotations

from pathlib import Path

import httpx
import pytest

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


async def test_lifespan_serves_the_agent_runner_by_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.delenv("APP_RUNNER", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("RAG_EMBEDDINGS_PROVIDER", "hash")
    monkeypatch.setenv("RAG_QDRANT_PATH", str(tmp_path / "qdrant"))
    monkeypatch.delenv("QDRANT_URL", raising=False)

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            health = (await client.get("/api/health")).json()
            config = (await client.get("/api/config")).json()

    assert health["checks"]["runner"]["detail"] == "agent"
    assert config["rag"]["chunks"]
    assert config["demo_accounts"]
