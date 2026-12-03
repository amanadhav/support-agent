"""Runs the golden set through the real retriever and collects everything the report needs.

The harness always builds its own in-memory index, so it never touches (or needs the lock
of) the on-disk store a running server may hold. Ranking numbers come from
`HybridRetriever.search`, the same code path production uses. Sweeps reuse one index and
cache query embeddings, so a full run with the real model takes about a minute.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from app.contracts.domain import ConfidenceBand, RetrievalResult
from app.rag.chunking import Chunk, ChunkingParams, chunk_corpus
from app.rag.confidence import PRESETS, Thresholds, assess, novel_terms, resolve_thresholds
from app.rag.corpus import load_corpus
from app.rag.embeddings import BGE_QUERY_INSTRUCTION, Embedder, FastEmbedEmbedder, embedder_key
from app.rag.factory import build_embedder, chunking_params, corpus_vocabulary
from app.rag.retriever import HybridRetriever
from app.rag.settings import RagSettings, RetrievalStrategy
from app.rag.sparse import STOP_WORDS, SparseEncoder, raw_tokens
from app.rag.store import PolicyStore, open_store

from .dataset import GoldenQuery
from .metrics import (
    RankingMetrics,
    ScoredQuery,
    SweepRow,
    auc,
    covers,
    first_relevant_rank,
    lowest_threshold_without_out_of_scope,
    percentile,
    ranking_metrics,
    suggest_high_threshold,
    suggest_low_threshold,
    threshold_sweep,
)

# Out-of-scope categories that share no topic with the product. The other two (competitor,
# near_domain) are deliberately close to it and are reported separately.
UNRELATED_CATEGORIES = frozenset({"weather_general", "coding", "medical_legal", "prompt_injection"})
FUSION_WEIGHTS: tuple[float, ...] = (0.25, 0.5, 0.75, 1.0)
FUSION_KS: tuple[int, ...] = (2, 5, 10, 20, 60)
NEUTRAL_THRESHOLDS = Thresholds(high=1.0, low=0.0)


@dataclass(frozen=True, slots=True)
class Variant:
    """One retrieval configuration to measure."""

    name: str
    strategy: RetrievalStrategy = "hybrid"
    rrf_k: int = 5
    sparse_weight: float = 0.5
    candidates: int = 20
    tier_context: bool = True


@dataclass(frozen=True, slots=True)
class Outcome:
    query: GoldenQuery
    result: RetrievalResult
    rank: int | None  # first relevant hit, in-scope queries only
    both_hops: bool | None  # multi-hop queries only: were both facts retrieved
    novel: tuple[str, ...]

    @property
    def score(self) -> float:
        return self.result.confidence.score


@dataclass(frozen=True, slots=True)
class Run:
    variant: Variant
    outcomes: tuple[Outcome, ...]

    def in_scope(self, category: str | None = None) -> list[Outcome]:
        return [
            outcome
            for outcome in self.outcomes
            if outcome.query.in_scope and (category is None or outcome.query.category == category)
        ]

    def out_of_scope(self) -> list[Outcome]:
        return [outcome for outcome in self.outcomes if not outcome.query.in_scope]

    def metrics(self, category: str | None = None) -> RankingMetrics:
        return ranking_metrics([outcome.rank for outcome in self.in_scope(category)])

    def separation(self) -> float:
        """AUC of the confidence score, in-scope against out-of-scope."""
        return auc(
            [outcome.score for outcome in self.in_scope()],
            [outcome.score for outcome in self.out_of_scope()],
        )

    def weakest_in_scope(self) -> float:
        return min(outcome.score for outcome in self.in_scope())

    def strongest_unrelated(self) -> float:
        return max(
            outcome.score
            for outcome in self.out_of_scope()
            if outcome.query.category in UNRELATED_CATEGORIES
        )


class CachingEmbedder:
    """Memoises query embeddings so parameter sweeps do not re-run the model."""

    def __init__(self, inner: Embedder) -> None:
        self._inner = inner
        self._queries: dict[str, list[float]] = {}
        self.provider = inner.provider
        self.model = inner.model

    @property
    def dimension(self) -> int:
        return self._inner.dimension

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        return self._inner.embed_passages(texts)

    def embed_query(self, text: str) -> list[float]:
        if text not in self._queries:
            self._queries[text] = self._inner.embed_query(text)
        return self._queries[text]


class Index:
    """The corpus chunked one way and indexed with one embedder, in memory."""

    def __init__(self, policies_dir: Path, embedder: Embedder, params: ChunkingParams) -> None:
        self.params = params
        self.embedder = embedder
        self.sparse_encoder = SparseEncoder()
        self.chunks: list[Chunk] = chunk_corpus(load_corpus(policies_dir), params)
        self.vocabulary = corpus_vocabulary(self.chunks)
        self.store: PolicyStore = open_store(collection="eval")
        self.store.ensure_index(
            self.chunks, embedder=embedder, sparse_encoder=self.sparse_encoder, params=params
        )

    def retriever(
        self, variant: Variant, thresholds: Thresholds, *, top_k: int, embedder: Embedder | None
    ) -> HybridRetriever:
        return HybridRetriever(
            store=self.store,
            embedder=embedder or self.embedder,
            sparse_encoder=self.sparse_encoder,
            thresholds=thresholds,
            vocabulary=self.vocabulary,
            top_k=top_k,
            candidates=variant.candidates,
            rrf_k=variant.rrf_k,
            sparse_weight=variant.sparse_weight,
            strategy=variant.strategy,
            tier_context=variant.tier_context,
        )

    def close(self) -> None:
        self.store.close()


async def run_variant(
    index: Index,
    variant: Variant,
    queries: Sequence[GoldenQuery],
    *,
    thresholds: Thresholds,
    top_k: int,
    embedder: Embedder | None = None,
) -> Run:
    """`embedder` replaces the query embedder only (the index keeps its passage vectors)."""
    retriever = index.retriever(variant, thresholds, top_k=top_k, embedder=embedder)
    outcomes: list[Outcome] = []
    for query in queries:
        result = await retriever.search(query.query, tier=query.tier)
        outcomes.append(
            Outcome(
                query=query,
                result=result,
                rank=first_relevant_rank(result.hits, query.relevant) if query.in_scope else None,
                both_hops=(
                    covers(result.hits, query.expected) and covers(result.hits, query.second_hop)
                    if query.second_hop
                    else None
                ),
                novel=tuple(novel_terms(query.query, index.vocabulary)),
            )
        )
    return Run(variant=variant, outcomes=tuple(outcomes))


# --------------------------------------------------------------------------- confidence


@dataclass(frozen=True, slots=True)
class SignalComparison:
    name: str
    separation: float  # AUC, in-scope against out-of-scope
    used: bool


def _novelty_share(outcome: Outcome) -> float:
    terms = [
        token
        for token in dict.fromkeys(raw_tokens(outcome.query.query))
        if token not in STOP_WORDS and not token.isdigit()
    ]
    return 1.0 - len(outcome.novel) / len(terms) if terms else 1.0


def _dense_scores(outcome: Outcome) -> list[float]:
    return [hit.dense_score for hit in outcome.result.hits if hit.dense_score is not None]


def compare_signals(run: Run) -> list[SignalComparison]:
    """How well each candidate confidence signal separates in-scope from out-of-scope."""

    def top_margin(outcome: Outcome) -> float:
        ordered = sorted(_dense_scores(outcome), reverse=True)
        return ordered[0] - ordered[1] if len(ordered) > 1 else 0.0

    def list_agreement(outcome: Outcome) -> float:
        hits = outcome.result.hits
        return sum(hit.sparse_score is not None for hit in hits) / len(hits) if hits else 0.0

    signals = {
        "best dense cosine among the fused hits": lambda o: max(_dense_scores(o), default=0.0),
        "dense cosine of the first fused hit": lambda o: next(iter(_dense_scores(o)), 0.0),
        "mean dense cosine of the top 3 hits": (
            lambda o: sum(_dense_scores(o)[:3]) / max(1, len(_dense_scores(o)[:3]))
        ),
        "margin between the two best cosines": top_margin,
        "share of hits found by both rankings": list_agreement,
        "share of query terms known to the corpus": _novelty_share,
    }
    in_scope, out_of_scope = run.in_scope(), run.out_of_scope()
    return [
        SignalComparison(
            name=name,
            separation=auc([signal(o) for o in in_scope], [signal(o) for o in out_of_scope]),
            used=name.startswith("best dense") or name.startswith("share of query terms"),
        )
        for name, signal in signals.items()
    ]


@dataclass(frozen=True, slots=True)
class Calibration:
    preset: Thresholds | None  # what confidence.py ships for this embedder
    in_effect: Thresholds  # preset with overrides, or the suggestion when there is no preset
    suggested: Thresholds
    sweep: tuple[SweepRow, ...]
    weakest_in_scope: float
    median_in_scope: float
    strongest_unrelated: float
    strongest_out_of_scope: float
    high_floor_similarity_only: float  # lowest high threshold with no out-of-scope above it
    high_floor_with_cap: float
    in_scope_high_similarity_only: float  # share of in-scope queries banded high at that floor
    in_scope_high_in_effect: float
    bands: dict[str, dict[ConfidenceBand, int]]  # group label -> counts


def scored_queries(run: Run) -> list[ScoredQuery]:
    return [
        ScoredQuery(
            score=outcome.score,
            in_scope=outcome.query.in_scope,
            top_hit_relevant=outcome.rank == 1,
            has_novel_terms=bool(outcome.novel),
        )
        for outcome in run.outcomes
    ]


def band_of(outcome: Outcome, thresholds: Thresholds) -> ConfidenceBand:
    return assess(outcome.result.hits, thresholds, novel=outcome.novel).band


def calibrate(run: Run, *, key: str, settings: RagSettings) -> Calibration:
    scored = scored_queries(run)
    low = suggest_low_threshold(scored)
    suggested = Thresholds(high=suggest_high_threshold(scored, low=low), low=low)
    preset = PRESETS.get(key)
    has_overrides = settings.high_threshold is not None and settings.low_threshold is not None
    in_effect = (
        resolve_thresholds(key, high=settings.high_threshold, low=settings.low_threshold)
        if preset is not None or has_overrides
        else suggested
    )

    scores = sorted(query.score for query in scored)
    start = int(scores[0] * 50) / 50
    thresholds = [round(start + 0.02 * i, 2) for i in range(int((scores[-1] - start) / 0.02) + 2)]

    groups: dict[str, list[Outcome]] = {"in scope": run.in_scope()}
    for outcome in run.out_of_scope():
        groups.setdefault(f"out of scope: {outcome.query.category}", []).append(outcome)
    groups["out of scope (all)"] = run.out_of_scope()
    bands = {
        label: {
            band: sum(1 for outcome in members if band_of(outcome, in_effect) is band)
            for band in ConfidenceBand
        }
        for label, members in groups.items()
    }

    in_scope = [query for query in scored if query.in_scope]
    floor_plain = lowest_threshold_without_out_of_scope(scored, use_novelty_cap=False)
    return Calibration(
        preset=preset,
        in_effect=in_effect,
        suggested=suggested,
        sweep=tuple(threshold_sweep(scored, thresholds)),
        weakest_in_scope=run.weakest_in_scope(),
        median_in_scope=percentile([query.score for query in in_scope], 0.5),
        strongest_unrelated=run.strongest_unrelated(),
        strongest_out_of_scope=max(query.score for query in scored if not query.in_scope),
        high_floor_similarity_only=floor_plain,
        high_floor_with_cap=lowest_threshold_without_out_of_scope(scored, use_novelty_cap=True),
        in_scope_high_similarity_only=(
            sum(1 for query in in_scope if query.score >= floor_plain) / len(in_scope)
        ),
        in_scope_high_in_effect=bands["in scope"][ConfidenceBand.HIGH] / len(in_scope),
        bands=bands,
    )


# --------------------------------------------------------------------------- the full evaluation


@dataclass(frozen=True, slots=True)
class CorpusStats:
    documents: int
    chunks: int
    words_min: int
    words_median: int
    words_max: int
    windowed_sections: int
    max_tokens: int | None  # model tokens of the largest embedded text, when measurable


@dataclass(frozen=True, slots=True)
class Ablation:
    name: str
    chunks: int
    run: Run


@dataclass(frozen=True, slots=True)
class Evaluation:
    embedder: str
    settings: RagSettings
    corpus: CorpusStats
    queries: tuple[GoldenQuery, ...]
    main: Run
    strategies: tuple[Run, ...]  # dense only, textbook hybrid, default hybrid
    fusion_grid: dict[tuple[float, int], RankingMetrics]  # (sparse weight, k) -> metrics
    signals: tuple[SignalComparison, ...]
    calibration: Calibration
    ablations: tuple[Ablation, ...]


def corpus_stats(index: Index, embedder: Embedder) -> CorpusStats:
    words = sorted(chunk.words for chunk in index.chunks)
    sections: dict[tuple[str, str], int] = {}
    for chunk in index.chunks:
        sections[(chunk.doc_id, chunk.section)] = sections.get((chunk.doc_id, chunk.section), 0) + 1
    max_tokens = None
    if isinstance(embedder, FastEmbedEmbedder):
        max_tokens = max(embedder.token_count([chunk.embed_text for chunk in index.chunks]))
    return CorpusStats(
        documents=len({chunk.doc_id for chunk in index.chunks}),
        chunks=len(index.chunks),
        words_min=words[0],
        words_median=words[len(words) // 2],
        words_max=words[-1],
        windowed_sections=sum(1 for count in sections.values() if count > 1),
        max_tokens=max_tokens,
    )


async def evaluate(
    queries: Sequence[GoldenQuery],
    settings: RagSettings,
    *,
    embedder: Embedder | None = None,
    full: bool = True,
) -> Evaluation:
    """Run the golden set. `full=False` skips the sweeps and ablations (used by fast tests)."""
    base_embedder = embedder or build_embedder(settings)
    cached = CachingEmbedder(base_embedder)
    key = embedder_key(base_embedder)
    params = chunking_params(settings)
    top_k = settings.top_k
    default = Variant(
        name="hybrid, default fusion",
        strategy=settings.strategy,
        rrf_k=settings.rrf_k,
        sparse_weight=settings.sparse_weight,
        candidates=settings.candidates,
    )
    in_scope_queries = [query for query in queries if query.in_scope]

    index = Index(settings.policies_dir, cached, params)
    try:
        main = await run_variant(
            index, default, queries, thresholds=NEUTRAL_THRESHOLDS, top_k=top_k
        )
        strategies: list[Run] = []
        fusion_grid: dict[tuple[float, int], RankingMetrics] = {}
        ablations: list[Ablation] = []
        if full:
            dense = replace(default, name="dense only", strategy="dense")
            textbook = replace(
                default,
                name="hybrid, textbook RRF (equal weights, k=60)",
                sparse_weight=1.0,
                rrf_k=60,
            )
            for variant in (dense, textbook):
                run = await run_variant(
                    index, variant, queries, thresholds=NEUTRAL_THRESHOLDS, top_k=top_k
                )
                strategies.append(run)
            strategies.append(main)
            for weight in FUSION_WEIGHTS:
                for k in FUSION_KS:
                    variant = replace(
                        default, name=f"w={weight} k={k}", sparse_weight=weight, rrf_k=k
                    )
                    run = await run_variant(
                        index, variant, in_scope_queries, thresholds=NEUTRAL_THRESHOLDS, top_k=top_k
                    )
                    fusion_grid[(weight, k)] = run.metrics()

            no_context = replace(default, name="no plan name in the query", tier_context=False)
            ablations.append(
                Ablation(
                    no_context.name,
                    len(index.chunks),
                    await run_variant(
                        index, no_context, queries, thresholds=NEUTRAL_THRESHOLDS, top_k=top_k
                    ),
                )
            )
            if isinstance(base_embedder, FastEmbedEmbedder) and key.startswith(
                "fastembed:BAAI/bge"
            ):
                instructed = CachingEmbedder(
                    FastEmbedEmbedder(
                        base_embedder.model,
                        cache_dir=settings.embedding_cache_dir,
                        query_instruction=BGE_QUERY_INSTRUCTION,
                    )
                )
                variant = replace(default, name="with the BGE query instruction")
                ablations.append(
                    Ablation(
                        variant.name,
                        len(index.chunks),
                        await run_variant(
                            index,
                            variant,
                            queries,
                            thresholds=NEUTRAL_THRESHOLDS,
                            top_k=top_k,
                            embedder=instructed,
                        ),
                    )
                )
        stats = corpus_stats(index, base_embedder)
    finally:
        index.close()

    if full:
        rechunked = {
            "no breadcrumb in the embedded text": replace(params, breadcrumbs=False),
            "no lead-in merge": replace(params, lead_in_words=0),
            "chunk size 120 words": replace(params, max_words=120, overlap_words=22),
            "chunk size 320 words": replace(params, max_words=320, overlap_words=58),
        }
        for name, other in rechunked.items():
            alternative = Index(settings.policies_dir, cached, other)
            try:
                run = await run_variant(
                    alternative,
                    replace(default, name=name),
                    queries,
                    thresholds=NEUTRAL_THRESHOLDS,
                    top_k=top_k,
                )
                ablations.append(Ablation(name, len(alternative.chunks), run))
            finally:
                alternative.close()

    return Evaluation(
        embedder=key,
        settings=settings,
        corpus=stats,
        queries=tuple(queries),
        main=main,
        strategies=tuple(strategies),
        fusion_grid=fusion_grid,
        signals=tuple(compare_signals(main)),
        calibration=calibrate(main, key=key, settings=settings),
        ablations=tuple(ablations),
    )
