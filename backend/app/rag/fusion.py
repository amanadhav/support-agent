"""Reciprocal rank fusion (RRF) of ranked lists.

Dense cosine scores and BM25 scores live on different scales, and the BM25 scale changes
with the query length and the corpus. RRF sidesteps score normalisation by using only the
ranks: score(d) = sum over lists of weight / (k + rank of d in that list). A passage that
both rankings place near the top beats a passage that only one of them likes, which is the
behaviour hybrid search is for.

k dampens the difference between adjacent ranks. 60 is the value from the original paper
(Cormack, Clarke, and Buettcher, 2009) and the usual default, kept here because the eval
sweep showed no reason to move it.

Fusion runs in this process, not inside Qdrant, for two reasons: the result is identical
in memory, embedded, and server modes, and the per-list ranks and raw scores stay
available, which the confidence signal and the observability drawer both need.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class FusedItem:
    key: str
    score: float
    ranks: tuple[int | None, ...]  # 1-based rank in each input list, None when absent


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[str]],
    *,
    k: int = 60,
    weights: Sequence[float] | None = None,
) -> list[FusedItem]:
    """Fuse ranked lists of keys, best first.

    Ties are broken by the best rank in the earliest list and then by key, so the output
    order is deterministic. A key repeated inside one list counts at its first position.
    """
    if k < 1:
        raise ValueError("k must be at least 1")
    if weights is None:
        weights = [1.0] * len(rankings)
    if len(weights) != len(rankings):
        raise ValueError("weights must have one entry per ranking")

    ranks: dict[str, list[int | None]] = {}
    for list_index, ranking in enumerate(rankings):
        for position, key in enumerate(ranking, start=1):
            slots = ranks.setdefault(key, [None] * len(rankings))
            if slots[list_index] is None:
                slots[list_index] = position

    def score(slots: Sequence[int | None]) -> float:
        return sum(
            weight / (k + rank)
            for weight, rank in zip(weights, slots, strict=True)
            if rank is not None
        )

    def tie_break(slots: Sequence[int | None]) -> tuple[float, ...]:
        return tuple(float("inf") if rank is None else float(rank) for rank in slots)

    fused = [FusedItem(key, score(slots), tuple(slots)) for key, slots in ranks.items()]
    fused.sort(key=lambda item: (-item.score, tie_break(item.ranks), item.key))
    return fused
