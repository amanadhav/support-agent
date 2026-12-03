"""search_tier_docs: the verified tier wins, passages are trimmed, failures are structured."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.contracts.domain import ChaosFlags, ConfidenceBand, RetrievalResult, Tier
from app.contracts.interfaces import RetrievalError, Retriever

from .support import FakeRetriever, Harness, make_harness


def test_the_fake_satisfies_the_retriever_protocol() -> None:
    assert isinstance(FakeRetriever(), Retriever)


async def test_returns_passages_confidence_and_the_full_retrieval(h: Harness) -> None:
    retriever = FakeRetriever(texts=("First passage.", "Second passage."))

    result = await h.call(
        "search_tier_docs", {"query": "duplicate charge refund"}, retriever=retriever
    )

    assert result.status == "ok"
    assert result.data == {
        "query": "duplicate charge refund",
        "tier": "all",
        "confidence": "high",
        "passages": [
            {
                "title": "Refunds and cancellations",
                "section": "Section 1",
                "text": "First passage.",
            },
            {
                "title": "Refunds and cancellations",
                "section": "Section 2",
                "text": "Second passage.",
            },
        ],
    }
    assert isinstance(result.retrieval, RetrievalResult)
    assert [hit.chunk_id for hit in result.retrieval.hits] == ["chunk-1", "chunk-2"]
    assert retriever.calls == [
        {"query": "duplicate charge refund", "tier": None, "top_k": 4, "chaos": ChaosFlags()}
    ]
    assert h.progress.messages == ["Searching policies"]


async def test_unverified_sessions_search_the_tier_the_model_asked_for(h: Harness) -> None:
    retriever = FakeRetriever()
    result = await h.call(
        "search_tier_docs", {"query": "sso setup", "tier": "enterprise"}, retriever=retriever
    )

    assert retriever.calls[0]["tier"] is Tier.ENTERPRISE
    assert result.data["tier"] == "enterprise" and "note" not in result.data
    assert h.progress.messages == ["Searching the Enterprise tier guide"]


@pytest.mark.parametrize("requested", [None, "pro", "enterprise", "free"])
async def test_the_verified_tier_wins_over_the_requested_tier(
    h: Harness, requested: str | None
) -> None:
    await h.verify("cus_bob")
    retriever = FakeRetriever()
    tool_input: dict[str, Any] = {"query": "audit logs"}
    if requested is not None:
        tool_input["tier"] = requested

    result = await h.call("search_tier_docs", tool_input, retriever=retriever)

    assert retriever.calls[0]["tier"] is Tier.PRO
    assert result.data["tier"] == "pro"
    assert h.progress.messages[-1] == "Searching the Pro tier guide"
    if requested in (None, "pro"):
        assert "note" not in result.data
    else:
        assert result.data["note"] == (
            f"Searched the verified customer's tier (pro), not the requested tier ({requested})."
        )


async def test_chaos_flags_and_top_k_reach_the_retriever() -> None:
    h = make_harness(docs_top_k=2)
    retriever = FakeRetriever()
    chaos = ChaosFlags(retrieval_down=True)

    await h.call("search_tier_docs", {"query": "refund window"}, retriever=retriever, chaos=chaos)

    assert retriever.calls[0]["top_k"] == 2
    assert retriever.calls[0]["chaos"] == chaos


async def test_long_passages_are_trimmed_at_a_word_boundary() -> None:
    h = make_harness(docs_passage_chars=80)
    long_text = "Refunds for Pro plans   are available\nwithin thirty days of the charge. " * 5

    result = await h.call(
        "search_tier_docs", {"query": "refunds"}, retriever=FakeRetriever(texts=(long_text,))
    )

    text = result.data["passages"][0]["text"]
    assert text.endswith("...") and len(text) <= 83
    assert "  " not in text and "\n" not in text
    assert text.removesuffix("...").split()[-1] in long_text.split()
    # The retrieval handed to the orchestrator keeps the full text for citations.
    assert result.retrieval.hits[0].text == long_text


@pytest.mark.parametrize(
    ("band", "texts", "guided"),
    [
        (ConfidenceBand.HIGH, ("A passage.",), False),
        (ConfidenceBand.MEDIUM, ("A passage.",), False),
        (ConfidenceBand.LOW, ("A passage.",), True),
        (ConfidenceBand.HIGH, (), True),
    ],
)
async def test_weak_results_come_with_guidance_not_to_guess(
    h: Harness, band: ConfidenceBand, texts: tuple[str, ...], guided: bool
) -> None:
    result = await h.call(
        "search_tier_docs", {"query": "pricing"}, retriever=FakeRetriever(band, texts=texts)
    )

    assert result.status == "ok" and result.data["confidence"] == band.value
    assert ("guidance" in result.data) is guided
    if guided:
        assert "Do not answer" in result.data["guidance"]


async def test_no_retriever_is_reported_as_unavailable(h: Harness) -> None:
    result = await h.call("search_tier_docs", {"query": "refund window"})

    assert result.status == "error"
    assert result.error.code == "RETRIEVAL_UNAVAILABLE"
    assert result.error.retryable is False
    assert "Do not answer policy details from memory" in result.error.message
    assert result.retrieval is None and result.attempts == 1


async def test_a_retrieval_error_is_reported_and_not_retried(h: Harness) -> None:
    retriever = FakeRetriever(error=RetrievalError("qdrant is down"))

    result = await h.call("search_tier_docs", {"query": "refund window"}, retriever=retriever)

    assert result.status == "error"
    assert result.error.code == "RETRIEVAL_UNAVAILABLE"
    assert result.error.retryable is True
    assert "qdrant" not in result.error.message
    assert result.attempts == 1 and len(retriever.calls) == 1
    assert result.retrieval is None


class HangingRetriever(FakeRetriever):
    async def search(self, query: str, **kwargs: Any) -> RetrievalResult:
        self.calls.append({"query": query, **kwargs})
        await asyncio.sleep(30)
        raise AssertionError("the attempt timeout should have cancelled this")


async def test_a_hanging_retriever_times_out_and_is_retried() -> None:
    h = make_harness(attempt_timeout_ms=10)
    retriever = HangingRetriever()

    result = await h.call("search_tier_docs", {"query": "refund window"}, retriever=retriever)

    assert result.status == "error"
    assert result.error.code == "UPSTREAM_TIMEOUT"
    assert result.error.retryable is True
    assert "The policy library did not answer after 3 attempts" in result.error.message
    assert result.attempts == 3 and len(retriever.calls) == 3
    assert h.progress.messages == [
        "Searching policies",
        "Retrying, attempt 2 of 3",
        "Retrying, attempt 3 of 3",
    ]


async def test_the_timeout_can_be_switched_off() -> None:
    h = make_harness(attempt_timeout_ms=0)

    class SlowRetriever(FakeRetriever):
        async def search(self, query: str, **kwargs: Any) -> RetrievalResult:
            await asyncio.sleep(0.02)
            return await super().search(query, **kwargs)

    result = await h.call("search_tier_docs", {"query": "refunds"}, retriever=SlowRetriever())
    assert result.status == "ok"
