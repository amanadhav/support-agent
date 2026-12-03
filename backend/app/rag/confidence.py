"""Turns retrieval evidence into a confidence band: the pre-answer grounding guardrail.

The agent uses the band before it spends any model tokens:

* low: the knowledge base probably does not cover the question. The gate escalates or
  declines instead of answering.
* medium: something relevant was found, but not strongly enough to trust on its own. The
  model answers from the passages and the answer is verified against them.
* high: the best passage clearly addresses the question. Only this band is trusted enough
  to quote a passage directly when the model chain is down.

The costs are asymmetric, and the design follows them. A real customer question that lands
in `low` is a needless escalation, so `low` is set for recall: no in-scope query of the
golden set falls into it. An unrelated question that lands in `high` would be answered
with an irrelevant policy and no further check, so `high` is set for precision and needs
two independent pieces of evidence.

Primary signal: dense cosine similarity. The score is the best cosine among the fused
hits, that is, how close the closest passage we are about to show is. It is the only
signal whose scale is stable across queries (BM25 scores grow with query length, and
fused RRF scores only rank). evals/report.md compares it with the alternatives that were
considered. The cosine of the first fused hit, the mean of the top three, the margin
between the best two hits, and agreement between the dense and lexical lists all separate
in-scope from out-of-scope queries worse, so none of them is used.

Corroborating signal: lexical novelty. Cosine similarity alone cannot tell "How do I
rotate my API key?" from "How do I rotate my AWS access keys?": the action matches and
only the product differs. Such near-domain questions score as high as genuine ones. What
does give them away is cheap: they contain a content word the knowledge base has never
used. So `high` additionally requires that every content term of the query (after stop
words and stemming, ignoring bare numbers) occurs somewhere in the corpus. A query with a
novel term is capped at `medium`, where verification still runs. On the golden set this
keeps every out-of-scope query out of `high` at a threshold that would otherwise admit
several, see the calibration section of the report. The cap never lowers a band to `low`:
a paraphrase with an unusual word is still a customer question.

Thresholds are presets per embedder, because every embedding model has its own similarity
scale. They are derived by the eval harness (evals/run_retrieval.py) on this corpus:

* low threshold: just under the weakest in-scope query, so recall of the gate is 100
  percent on the golden set, with a small safety margin.
* high threshold: the lowest similarity above which the top hit is the right passage for
  at least 95 percent of in-scope queries.

RAG_HIGH_THRESHOLD and RAG_LOW_THRESHOLD override the presets. An embedder without a
preset must be calibrated first: guessing a threshold for an unknown similarity scale
would make the gate meaningless, so that case is an error, not a default.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass

from app.contracts.domain import Confidence, ConfidenceBand, RetrievedChunk

from .sparse import STOP_WORDS, raw_tokens, stem


class ConfidenceConfigError(ValueError):
    """Thresholds are missing for the embedder or are inconsistent."""


@dataclass(frozen=True, slots=True)
class Thresholds:
    high: float
    low: float

    def __post_init__(self) -> None:
        if not 0.0 <= self.low < self.high <= 1.0:
            raise ConfidenceConfigError(
                f"thresholds must satisfy 0 <= low < high <= 1, got low={self.low} high={self.high}"
            )


# Calibrated with `python -m evals.run_retrieval` on this corpus. See evals/report.md.
PRESETS: dict[str, Thresholds] = {
    "fastembed:BAAI/bge-small-en-v1.5": Thresholds(high=0.70, low=0.58),
    "hash:hashing-v1": Thresholds(high=0.30, low=0.08),
}


def resolve_thresholds(
    embedder_key: str, *, high: float | None = None, low: float | None = None
) -> Thresholds:
    """Preset for the embedder, with either side overridable."""
    preset = PRESETS.get(embedder_key)
    if preset is None:
        if high is None or low is None:
            raise ConfidenceConfigError(
                f"no calibrated thresholds for embedder {embedder_key!r}: run "
                "'python -m evals.run_retrieval' with it and set RAG_HIGH_THRESHOLD and "
                "RAG_LOW_THRESHOLD from the report"
            )
        return Thresholds(high=high, low=low)
    return Thresholds(
        high=preset.high if high is None else high,
        low=preset.low if low is None else low,
    )


def novel_terms(query: str, vocabulary: Collection[str]) -> list[str]:
    """Content words of the query whose stem never occurs in the knowledge base.

    Returned as the customer wrote them (lower-cased), in order, without duplicates.
    Stop words and bare numbers are ignored: a quantity or a date is not a topic.
    """
    novel: dict[str, None] = {}
    for token in raw_tokens(query):
        if token in STOP_WORDS or token.isdigit():
            continue
        if stem(token) not in vocabulary:
            novel.setdefault(token)
    return list(novel)


def best_similarity(hits: Sequence[RetrievedChunk]) -> float:
    """Best dense cosine among the hits, clamped to 0..1. Zero when there is no evidence."""
    scores = [hit.dense_score for hit in hits if hit.dense_score is not None]
    return min(1.0, max(0.0, max(scores))) if scores else 0.0


def assess(
    hits: Sequence[RetrievedChunk],
    thresholds: Thresholds,
    *,
    novel: Sequence[str] = (),
) -> Confidence:
    """Band the evidence for one query. `novel` comes from `novel_terms`."""
    score = round(best_similarity(hits), 4)
    high, low = thresholds.high, thresholds.low
    if not hits:
        band = ConfidenceBand.LOW
        reason = "No passage matched the query."
    elif score < low:
        band = ConfidenceBand.LOW
        reason = (
            f"Top passage similarity {score:.2f} is below the low threshold {low:.2f}: "
            "the knowledge base probably does not cover this."
        )
    elif score < high:
        band = ConfidenceBand.MEDIUM
        reason = (
            f"Top passage similarity {score:.2f} is between the low threshold {low:.2f} "
            f"and the high threshold {high:.2f}."
        )
    elif novel:
        band = ConfidenceBand.MEDIUM
        # Only a count: the reason reaches traces and the drawer, and the terms are the
        # customer's own words (they could be a name or an email address).
        noun = "term never appears" if len(novel) == 1 else "terms never appear"
        reason = (
            f"Top passage similarity {score:.2f} is above the high threshold {high:.2f}, but "
            f"{len(novel)} query {noun} in the knowledge base. Capped at medium."
        )
    else:
        band = ConfidenceBand.HIGH
        reason = f"Top passage similarity {score:.2f} is above the high threshold {high:.2f}."
    return Confidence(band=band, score=score, high_threshold=high, low_threshold=low, reason=reason)
