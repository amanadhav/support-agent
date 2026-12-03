from __future__ import annotations

import httpx
from fastapi import APIRouter, FastAPI

from app.api import create_app
from app.container import Container
from app.contracts.api import ConfigResponse, HealthResponse, RagInfo, SessionSnapshot
from app.contracts.events import AgentEvent

from .support import POLICY, parse_sse


def error_of(response: httpx.Response) -> dict[str, str]:
    body = response.json()
    assert set(body) == {"error"}
    return body["error"]


async def new_session(client: httpx.AsyncClient) -> str:
    response = await client.post("/api/sessions")
    assert response.status_code == 201
    return SessionSnapshot.model_validate(response.json()).session_id


async def run_turn(
    client: httpx.AsyncClient, session_id: str, text: str = POLICY
) -> list[AgentEvent]:
    response = await client.post(
        "/api/chat/stream", json={"session_id": session_id, "message": text}
    )
    assert response.status_code == 200
    return parse_sse(response.text)


async def test_health_reports_unconfigured_parts_as_degraded(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/health")

    assert response.status_code == 200
    health = HealthResponse.model_validate(response.json())
    assert health.status == "degraded"
    assert health.checks["sessions"].status == "ok"
    assert health.checks["runner"].detail == "fixture"
    for name in ("llm", "retriever", "tools"):
        assert health.checks[name].detail == "not configured"


async def test_health_answers_503_when_the_session_store_is_down(
    client: httpx.AsyncClient, container: Container
) -> None:
    async def broken(session_id: str) -> None:
        raise OSError("disk gone")

    container.session_store.get = broken  # type: ignore[method-assign]

    response = await client.get("/api/health")

    assert response.status_code == 503
    assert response.json()["checks"]["sessions"] == {"status": "down", "detail": "OSError"}


async def test_config_degrades_without_llm_retriever_and_tools(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/config")

    assert response.status_code == 200
    config = ConfigResponse.model_validate(response.json())
    assert config.mock_llm is True
    assert config.llm == {"configured": False}
    assert config.rag is None
    assert config.chaos_enabled is True
    assert config.demo_accounts


async def test_config_reports_the_rag_info_of_the_container(
    client: httpx.AsyncClient, container: Container
) -> None:
    container.rag_info = RagInfo(
        strategy="hybrid",
        embedding_model="text-embedding-3-small",
        top_k=5,
        high_threshold=0.6,
        low_threshold=0.3,
        documents=4,
        chunks=40,
    )

    config = ConfigResponse.model_validate((await client.get("/api/config")).json())

    assert config.rag == container.rag_info


async def test_session_lifecycle(client: httpx.AsyncClient) -> None:
    session_id = await new_session(client)

    fetched = await client.get(f"/api/sessions/{session_id}")
    assert fetched.status_code == 200
    snapshot = SessionSnapshot.model_validate(fetched.json())
    assert (snapshot.session_id, snapshot.turn_count, snapshot.transcript) == (session_id, 0, [])

    assert (await client.delete(f"/api/sessions/{session_id}")).status_code == 204
    gone = await client.get(f"/api/sessions/{session_id}")
    assert gone.status_code == 404
    assert error_of(gone)["code"] == "SESSION_NOT_FOUND"


async def test_delete_unknown_session_is_idempotent(client: httpx.AsyncClient) -> None:
    assert (await client.delete("/api/sessions/sess_nope")).status_code == 204


async def test_unknown_session_is_404_on_every_session_route(client: httpx.AsyncClient) -> None:
    for method, path in (
        ("GET", "/api/sessions/sess_nope"),
        ("GET", "/api/sessions/sess_nope/traces"),
        ("POST", "/api/sessions/sess_nope/interrupt"),
        ("PUT", "/api/sessions/sess_nope/chaos"),
    ):
        response = await client.request(method, path, json={} if method == "PUT" else None)
        assert response.status_code == 404, path
        assert error_of(response)["code"] == "SESSION_NOT_FOUND"


async def test_oversized_resource_id_is_a_validation_error(client: httpx.AsyncClient) -> None:
    response = await client.get(f"/api/sessions/{'x' * 65}")

    assert response.status_code == 422
    assert error_of(response)["code"] == "INVALID_REQUEST"


async def test_chat_validation_error_uses_the_error_shape(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/chat/stream", json={"message": ""})

    assert response.status_code == 422
    error = error_of(response)
    assert error["code"] == "INVALID_REQUEST"
    assert "message" in error["message"]


async def test_unknown_route_and_wrong_method_use_the_error_shape(
    client: httpx.AsyncClient,
) -> None:
    missing = await client.get("/api/nothing")
    assert (missing.status_code, error_of(missing)["code"]) == (404, "NOT_FOUND")
    wrong = await client.put("/api/health")
    assert (wrong.status_code, error_of(wrong)["code"]) == (405, "METHOD_NOT_ALLOWED")


async def test_interrupt_with_no_running_turn_reports_false(client: httpx.AsyncClient) -> None:
    session_id = await new_session(client)

    response = await client.post(f"/api/sessions/{session_id}/interrupt", json={})

    assert response.status_code == 200
    assert response.json() == {"interrupted": False}


async def test_chaos_flags_are_stored_and_reset_after_the_next_turn(
    client: httpx.AsyncClient,
) -> None:
    session_id = await new_session(client)

    put = await client.put(f"/api/sessions/{session_id}/chaos", json={"llm_timeout": True})
    assert put.status_code == 200
    assert put.json()["llm_timeout"] is True
    stored = (await client.get(f"/api/sessions/{session_id}")).json()
    assert stored["chaos"]["llm_timeout"] is True

    await run_turn(client, session_id)

    after = (await client.get(f"/api/sessions/{session_id}")).json()
    assert after["chaos"]["llm_timeout"] is False


async def test_chaos_is_403_when_disabled(container: Container) -> None:
    container.settings.chaos_enabled = False
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(container)), base_url="http://testserver"
    ) as client:
        session_id = await new_session(client)

        put = await client.put(f"/api/sessions/{session_id}/chaos", json={"llm_timeout": True})
        assert (put.status_code, error_of(put)["code"]) == (403, "CHAOS_DISABLED")

        stream = await client.post(
            "/api/chat/stream",
            json={"session_id": session_id, "message": "hi", "chaos": {"llm_timeout": True}},
        )
        assert (stream.status_code, error_of(stream)["code"]) == (403, "CHAOS_DISABLED")

        config = (await client.get("/api/config")).json()
        assert config["chaos_enabled"] is False


async def test_traces_by_session_and_by_turn(client: httpx.AsyncClient) -> None:
    session_id = await new_session(client)
    first = await run_turn(client, session_id)
    second = await run_turn(client, session_id, "What is the weather in Phoenix today?")

    listed = await client.get(f"/api/sessions/{session_id}/traces")
    assert listed.status_code == 200
    traces = listed.json()
    assert [trace["turn_id"] for trace in traces] == [first[1].turn_id, second[1].turn_id]

    one = await client.get(f"/api/traces/{second[1].turn_id}")
    assert one.status_code == 200
    assert one.json()["turn_id"] == second[1].turn_id

    missing = await client.get("/api/traces/turn_nope")
    assert (missing.status_code, error_of(missing)["code"]) == (404, "TRACE_NOT_FOUND")


async def test_session_reflects_a_finished_turn(client: httpx.AsyncClient) -> None:
    session_id = await new_session(client)
    await run_turn(client, session_id)

    fetched = await client.get(f"/api/sessions/{session_id}")
    snapshot = SessionSnapshot.model_validate(fetched.json())

    assert snapshot.turn_count == 1
    assert [message.role for message in snapshot.transcript] == ["user", "assistant"]


async def test_request_id_is_echoed_or_generated(client: httpx.AsyncClient) -> None:
    echoed = await client.get("/api/health", headers={"X-Request-ID": "abc-123"})
    assert echoed.headers["X-Request-ID"] == "abc-123"

    generated = await client.get("/api/health", headers={"X-Request-ID": "bad id with spaces"})
    assert generated.headers["X-Request-ID"].startswith("req_")


async def test_cors_allows_the_configured_origin_only(client: httpx.AsyncClient) -> None:
    allowed = await client.get("/api/health", headers={"Origin": "http://localhost:3000"})
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:3000"
    other = await client.get("/api/health", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in other.headers


async def test_unexpected_exception_becomes_an_internal_error_without_details(
    container: Container,
) -> None:
    async def boom(session_id: str) -> None:
        raise RuntimeError("secret detail")

    container.session_store.get = boom  # type: ignore[method-assign]
    app = create_app(container)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://testserver",
    ) as client:
        response = await client.get("/api/sessions/sess_x", headers={"X-Request-ID": "rid-1"})

    assert response.status_code == 500
    assert error_of(response)["code"] == "INTERNAL"
    assert "secret" not in response.text
    assert response.headers["X-Request-ID"] == "rid-1"


async def test_extra_routers_are_served(container: Container) -> None:
    router = APIRouter()

    @router.get("/api/extra")
    async def extra() -> dict[str, bool]:
        return {"extra": True}

    container.extra_routers.append(router)
    app: FastAPI = create_app(container)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        assert (await client.get("/api/extra")).json() == {"extra": True}
