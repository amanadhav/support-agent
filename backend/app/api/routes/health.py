"""GET /api/health and GET /api/config.

Both answer whatever is missing: while the model gateway, the retriever, or the tool
registry are not wired they are reported as not configured, never as a server error.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, Literal

from fastapi import APIRouter, Response
from pydantic import ValidationError

from app.contracts.api import ConfigResponse, HealthCheck, HealthResponse, RagInfo
from app.contracts.interfaces import LLMGateway, Retriever, SessionStore

if TYPE_CHECKING:
    from app.container import Container

logger = logging.getLogger(__name__)

_CHECK_TIMEOUT_SECONDS = 2.0
_NOT_CONFIGURED = "not configured"
_SEVERITY: dict[str, int] = {"ok": 0, "degraded": 1, "down": 2}


def build_router(container: Container) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["platform"])
    settings = container.settings

    @router.get(
        "/health",
        response_model=HealthResponse,
        responses={503: {"model": HealthResponse, "description": "A required part is down"}},
    )
    async def health(response: Response) -> HealthResponse:
        """Report each part of the system. Answers 503 only when a check is down."""
        checks = {
            "sessions": await _check_sessions(container.session_store),
            "runner": HealthCheck(status="ok", detail=settings.runner),
            "llm": _check_configured(container.llm),
            "retriever": await _check_retriever(container.retriever),
            "tools": _check_configured(container.tools),
        }
        status = _worst(checks.values())
        if status == "down":
            response.status_code = 503
        return HealthResponse(status=status, version=settings.version, checks=checks)

    @router.get("/config", response_model=ConfigResponse)
    async def config() -> ConfigResponse:
        """Capabilities the UI adapts to."""
        llm = _describe_llm(container.llm)
        return ConfigResponse(
            version=settings.version,
            mock_llm=_is_mock(container.llm, llm),
            llm=llm,
            rag=container.rag_info or await _rag_info(container.retriever),
            voice=container.voice_capabilities,
            chaos_enabled=settings.chaos_enabled,
            demo_accounts=container.demo_accounts,
        )

    return router


def _worst(checks: Iterable[HealthCheck]) -> Literal["ok", "degraded", "down"]:
    return max((check.status for check in checks), key=_SEVERITY.__getitem__)


def _check_configured(component: object | None) -> HealthCheck:
    if component is None:
        return HealthCheck(status="degraded", detail=_NOT_CONFIGURED)
    return HealthCheck(status="ok")


async def _check_sessions(store: SessionStore) -> HealthCheck:
    """A lookup that must miss: proves the store answers without touching real data."""
    try:
        async with asyncio.timeout(_CHECK_TIMEOUT_SECONDS):
            await store.get("sess_healthcheck")
    except Exception as error:
        logger.warning("session store health check failed", exc_info=error)
        return HealthCheck(status="down", detail=type(error).__name__)
    return HealthCheck(status="ok")


async def _check_retriever(retriever: Retriever | None) -> HealthCheck:
    if retriever is None:
        return HealthCheck(status="degraded", detail=_NOT_CONFIGURED)
    try:
        async with asyncio.timeout(_CHECK_TIMEOUT_SECONDS):
            await retriever.health()
    except Exception as error:
        logger.warning("retriever health check failed", exc_info=error)
        return HealthCheck(status="down", detail=type(error).__name__)
    return HealthCheck(status="ok")


def _describe_llm(llm: LLMGateway | None) -> dict[str, Any]:
    return {"configured": False} if llm is None else llm.describe()


def _is_mock(llm: LLMGateway | None, description: dict[str, Any]) -> bool:
    """True unless a real model answers: no gateway at all, or one that says it is a mock."""
    return llm is None or description.get("mock") is True or description.get("provider") == "mock"


async def _rag_info(retriever: Retriever | None) -> RagInfo | None:
    """Read the retrieval summary from the fields of `Retriever.health()` that match RagInfo.

    The retriever protocol has no typed summary, so a health report that lacks the
    required fields (or a retriever that is down) simply yields no summary.
    """
    if retriever is None:
        return None
    try:
        async with asyncio.timeout(_CHECK_TIMEOUT_SECONDS):
            report = await retriever.health()
        return RagInfo.model_validate(
            {name: report[name] for name in RagInfo.model_fields if name in report}
        )
    except ValidationError:
        return None
    except Exception as error:
        logger.warning("retriever summary unavailable", exc_info=error)
        return None
