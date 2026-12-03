"""Pure metric functions for the retrieval evals. No I/O, no models: easy to unit test."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from app.contracts.domain import RetrievedChunk

from .dataset import PassageRef


def first_relevant_rank(hits: Sequence[RetrievedChunk], refs: Sequence[PassageRef]) -> int | None:
    """1-based rank of the first hit that matches any reference, or None."""
    for hit in hits:
        if any(ref.matches(hit.doc_id, hit.section) for ref in refs):
            return hit.rank
    return None


def covers(hits: Sequence[RetrievedChunk], refs: Sequence[PassageRef]) -> bool:
    return first_relevant_rank(hits, refs) is not None


@dataclass(frozen=True, slots=True)
class RankingMetrics:
    queries: int
    hit_at_1: float
    hit_at_3: float
    hit_at_5: float
    mrr: float


def ranking_metrics(ranks: Sequence[int | None]) -> RankingMetrics:
    """Aggregate first-relevant ranks. A query with no relevant hit contributes zero."""
    total = len(ranks)
    if total == 0:
        return RankingMetrics(0, 0.0, 0.0, 0.0, 0.0)

    def hit_rate(cutoff: int) -> float:
        return sum(1 for rank in ranks if rank is not None and rank <= cutoff) / total

    reciprocal = sum(1.0 / rank for rank in ranks if rank is not None) / total
    return RankingMetrics(total, hit_rate(1), hit_rate(3), hit_rate(5), reciprocal)


def auc(positives: Sequence[float], negatives: Sequence[float]) -> float:
    """Probability that a random positive scores above a random negative (ties count half).

    1.0 is perfect separation, 0.5 is chance. Used to compare candidate confidence signals.
    """
    if not positives or not negatives:
        raise ValueError("auc needs at least one positive and one negative")
    wins = sum(
        1.0 if positive > negative else 0.5 if positive == negative else 0.0
        for positive in positives
        for negative in negatives
    )
    return wins / (len(positives) * len(negatives))


def percentile(values: Sequence[float], fraction: float) -> float:
    """Nearest-rank percentile, `fraction` in 0..1."""
    if not values:
        raise ValueError("percentile of an empty sequence")
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(fraction * len(ordered)) - 1))
    return ordered[index]


@dataclass(frozen=True, slots=True)
class ScoredQuery:
    """What calibration needs to know about one query."""

    score: float  # the confidence signal
    in_scope: bool
    top_hit_relevant: bool  # in-scope only: is the first hit a labelled passage
    has_novel_terms: bool


@dataclass(frozen=True, slots=True)
class SweepRow:
    threshold: float
    in_scope_at_or_above: float  # share of in-scope queries
    out_of_scope_at_or_above: float  # share of out-of-scope queries, similarity only
    out_of_scope_high: float  # share that would be banded high once the novelty cap applies
    precision_at_1: float | None  # in-scope queries at or above: share with a right top hit


def threshold_sweep(queries: Sequence[ScoredQuery], thresholds: Sequence[float]) -> list[SweepRow]:
    in_scope = [query for query in queries if query.in_scope]
    out_of_scope = [query for query in queries if not query.in_scope]
    rows: list[SweepRow] = []
    for threshold in thresholds:
        above_in = [query for query in in_scope if query.score >= threshold]
        above_out = [query for query in out_of_scope if query.score >= threshold]
        rows.append(
            SweepRow(
                threshold=threshold,
                in_scope_at_or_above=len(above_in) / len(in_scope) if in_scope else 0.0,
                out_of_scope_at_or_above=len(above_out) / len(out_of_scope)
                if out_of_scope
                else 0.0,
                out_of_scope_high=(
                    sum(1 for query in above_out if not query.has_novel_terms) / len(out_of_scope)
                    if out_of_scope
                    else 0.0
                ),
                precision_at_1=(
                    sum(1 for query in above_in if query.top_hit_relevant) / len(above_in)
                    if above_in
                    else None
                ),
            )
        )
    return rows


def suggest_low_threshold(queries: Sequence[ScoredQuery], *, margin: float = 0.02) -> float:
    """Recall first: just under the weakest in-scope query, rounded down to two decimals."""
    weakest = min(query.score for query in queries if query.in_scope)
    return max(0.0, math.floor((weakest - margin) * 100) / 100)


def suggest_high_threshold(
    queries: Sequence[ScoredQuery],
    *,
    low: float,
    target_precision: float = 0.95,
    step: float = 0.01,
) -> float:
    """Lowest threshold above `low` where the top hit is right for `target_precision` of
    the in-scope queries at or above it. Falls back to the best in-scope score.
    """
    in_scope = [query for query in queries if query.in_scope]
    ceiling = max(query.score for query in in_scope)
    steps = int(round((ceiling - low) / step))
    for index in range(1, steps + 1):
        threshold = round(low + index * step, 2)
        above = [query for query in in_scope if query.score >= threshold]
        if not above:
            break
        if sum(1 for query in above if query.top_hit_relevant) / len(above) >= target_precision:
            return threshold
    return round(ceiling, 2)


def lowest_threshold_without_out_of_scope(
    queries: Sequence[ScoredQuery], *, use_novelty_cap: bool
) -> float:
    """Smallest two-decimal threshold at which no out-of-scope query would be banded high."""
    blocking = [
        query.score
        for query in queries
        if not query.in_scope and not (use_novelty_cap and query.has_novel_terms)
    ]
    if not blocking:
        return 0.0
    return math.floor(max(blocking) * 100) / 100 + 0.01
