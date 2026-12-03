from __future__ import annotations

import pytest

from app.contracts.domain import ConfidenceBand, RetrievedChunk
from app.rag.confidence import (
    ConfidenceConfigError,
    Thresholds,
    assess,
    best_similarity,
    novel_terms,
    resolve_thresholds,
)
from app.rag.fusion import reciprocal_rank_fusion


def test_rrf_scores_follow_the_formula() -> None:
    fused = reciprocal_rank_fusion([["a", "b", "c"], ["b", "a"]], k=10)
    scores = {item.key: item.score for item in fused}
    assert scores["a"] == pytest.approx(1 / 11 + 1 / 12)
    assert scores["b"] == pytest.approx(1 / 12 + 1 / 11)
    assert scores["c"] == pytest.approx(1 / 13)
    assert fused[-1].key == "c"


def test_rrf_rewards_agreement_between_lists() -> None:
    fused = reciprocal_rank_fusion([["x", "shared"], ["y", "shared"]], k=5)
    assert fused[0].key == "shared"
    assert fused[0].ranks == (2, 2)


def test_rrf_weights_scale_each_list_and_ties_are_deterministic() -> None:
    fused = reciprocal_rank_fusion([["a"], ["b"]], k=5, weights=[1.0, 0.5])
    assert [item.key for item in fused] == ["a", "b"]
    tie = reciprocal_rank_fusion([["b"], ["a"]], k=5)
    assert [item.key for item in tie] == ["b", "a"]  # earliest list wins the tie
    assert tie[1].ranks == (None, 1)


def test_rrf_counts_a_repeated_key_once_and_validates_input() -> None:
    fused = reciprocal_rank_fusion([["a", "a"]], k=1)
    assert fused[0].score == pytest.approx(1 / 2)
    with pytest.raises(ValueError):
        reciprocal_rank_fusion([["a"]], k=0)
    with pytest.raises(ValueError):
        reciprocal_rank_fusion([["a"], ["b"]], weights=[1.0])


def hit(dense: float | None, rank: int = 1) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=f"c{rank}",
        doc_id="d",
        title="T",
        section="S",
        tier="all",
        text="t",
        rank=rank,
        score=0.1,
        dense_score=dense,
    )


THRESHOLDS = Thresholds(high=0.7, low=0.5)


@pytest.mark.parametrize(
    ("dense", "band"),
    [(0.9, ConfidenceBand.HIGH), (0.7, ConfidenceBand.HIGH), (0.6, ConfidenceBand.MEDIUM)]
    + [(0.5, ConfidenceBand.MEDIUM), (0.49, ConfidenceBand.LOW), (0.0, ConfidenceBand.LOW)],
)
def test_banding_follows_the_thresholds(dense: float, band: ConfidenceBand) -> None:
    confidence = assess([hit(dense)], THRESHOLDS)
    assert confidence.band is band
    assert confidence.score == dense
    assert confidence.reason.endswith(".")


def test_the_best_cosine_among_hits_counts_not_the_first() -> None:
    assert best_similarity([hit(0.4, 1), hit(0.8, 2), hit(None, 3)]) == 0.8


def test_no_hits_is_low() -> None:
    confidence = assess([], THRESHOLDS)
    assert confidence.band is ConfidenceBand.LOW
    assert confidence.score == 0.0


def test_novel_terms_cap_high_at_medium_but_never_lower() -> None:
    capped = assess([hit(0.9)], THRESHOLDS, novel=["aws"])
    assert capped.band is ConfidenceBand.MEDIUM
    assert "1 query term never appears" in capped.reason
    assert "aws" not in capped.reason  # the customer's words stay out of traces
    many = assess([hit(0.9)], THRESHOLDS, novel=["a@b.example", "zed", "yo", "xi"])
    assert "4 query terms never appear" in many.reason and "b.example" not in many.reason
    assert assess([hit(0.6)], THRESHOLDS, novel=["aws"]).band is ConfidenceBand.MEDIUM
    assert assess([hit(0.2)], THRESHOLDS, novel=["aws"]).band is ConfidenceBand.LOW


def test_novel_terms_ignore_stop_words_numbers_and_known_stems() -> None:
    vocabulary = {"refund", "window", "pro"}
    assert novel_terms("What is the refund window for 30 days on Pro", vocabulary) == ["days"]
    assert novel_terms("Refunds for AWS and aws", vocabulary) == ["aws"]


def test_presets_exist_per_embedder_and_can_be_overridden() -> None:
    preset = resolve_thresholds("fastembed:BAAI/bge-small-en-v1.5")
    assert 0 < preset.low < preset.high < 1
    override = resolve_thresholds("hash:hashing-v1", high=0.9)
    assert override.high == 0.9
    assert override.low == resolve_thresholds("hash:hashing-v1").low


def test_unknown_embedder_requires_explicit_thresholds() -> None:
    with pytest.raises(ConfidenceConfigError, match="no calibrated thresholds"):
        resolve_thresholds("openai:other")
    assert resolve_thresholds("openai:other", high=0.8, low=0.4) == Thresholds(0.8, 0.4)


def test_inconsistent_thresholds_are_rejected() -> None:
    with pytest.raises(ConfidenceConfigError):
        Thresholds(high=0.4, low=0.6)
