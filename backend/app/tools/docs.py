"""The search_tier_docs tool: tier-scoped retrieval over the policy library."""

from __future__ import annotations

from typing import Any

from app.contracts.domain import ConfidenceBand, Tier
from app.contracts.interfaces import RetrievalError, ToolContext, ToolResult

from .deps import ToolDeps
from .errors import ErrorCode
from .formatting import trim_text
from .inputs import SearchTierDocsInput
from .results import failed, ok

_DO_NOT_GUESS = "Do not answer policy details from memory. Say so and offer to escalate."


def search_tier(call: SearchTierDocsInput, ctx: ToolContext) -> Tier | None:
    """The verified customer's tier wins over whatever tier the model asked for."""
    customer = ctx.session.customer
    return customer.tier if customer is not None else call.tier


async def search_tier_docs(
    call: SearchTierDocsInput, ctx: ToolContext, deps: ToolDeps
) -> ToolResult:
    if ctx.retriever is None:
        return failed(
            ErrorCode.RETRIEVAL_UNAVAILABLE,
            f"The policy library is not available in this environment. {_DO_NOT_GUESS}",
        )
    customer = ctx.session.customer
    tier = search_tier(call, ctx)
    try:
        result = await ctx.retriever.search(
            call.query, tier=tier, top_k=deps.settings.docs_top_k, chaos=ctx.chaos
        )
    except RetrievalError:
        return failed(
            ErrorCode.RETRIEVAL_UNAVAILABLE,
            f"The policy library cannot be searched right now. {_DO_NOT_GUESS}",
            retryable=True,
        )

    band = result.confidence.band
    data: dict[str, Any] = {
        "query": result.query,
        "tier": tier.value if tier else "all",
        "confidence": band.value,
        "passages": [
            {
                "title": hit.title,
                "section": hit.section,
                "text": trim_text(hit.text, deps.settings.docs_passage_chars),
            }
            for hit in result.hits
        ],
    }
    if customer is not None and call.tier is not None and call.tier is not customer.tier:
        data["note"] = (
            f"Searched the verified customer's tier ({customer.tier.value}), not the "
            f"requested tier ({call.tier.value})."
        )
    if band is ConfidenceBand.LOW or not result.hits:
        data["guidance"] = (
            "The library has no confident match. Do not answer from these passages or from "
            "memory: ask a clarifying question or offer to escalate."
        )
    return ok(data, retrieval=result)
