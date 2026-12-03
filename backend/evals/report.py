"""Renders an Evaluation as the markdown report committed at evals/report.md."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import date

from app.contracts.domain import ConfidenceBand

from .dataset import IN_SCOPE_CATEGORIES
from .harness import FUSION_KS, FUSION_WEIGHTS, Evaluation, Outcome, Run, band_of
from .metrics import RankingMetrics, percentile

CATEGORY_ORDER = ("direct", "paraphrase", "tier", "multi_hop", "keyword", "adversarial")
assert set(CATEGORY_ORDER) == IN_SCOPE_CATEGORIES


def _table(header: Sequence[str], rows: Iterable[Sequence[object]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    lines.extend("| " + " | ".join(str(cell) for cell in row) + " |" for row in rows)
    return lines


def _pct(value: float) -> str:
    return f"{value * 100:.0f}%"


def _metric_cells(metrics: RankingMetrics) -> list[str]:
    return [
        f"{metrics.hit_at_1:.3f}",
        f"{metrics.hit_at_3:.3f}",
        f"{metrics.hit_at_5:.3f}",
        f"{metrics.mrr:.3f}",
    ]


def _top_hit(outcome: Outcome) -> str:
    if not outcome.result.hits:
        return "no hits"
    hit = outcome.result.hits[0]
    return f"{hit.doc_id} > {hit.section}"


def _quality(evaluation: Evaluation) -> list[str]:
    main = evaluation.main
    rows = [["all in-scope", main.metrics().queries, *_metric_cells(main.metrics())]]
    for category in CATEGORY_ORDER:
        metrics = main.metrics(category)
        rows.append([category, metrics.queries, *_metric_cells(metrics)])
    multi = [outcome for outcome in main.in_scope("multi_hop") if outcome.both_hops is not None]
    both = sum(1 for outcome in multi if outcome.both_hops)
    latencies = [outcome.result.latency_ms for outcome in main.outcomes]
    return [
        "## Retrieval quality",
        "",
        "A hit is a returned passage that the golden set lists for the query (document and,",
        "where given, section). hit@k is the share of in-scope queries with a hit in the top k.",
        "MRR is the mean reciprocal rank of the first hit.",
        "",
        *_table(["Queries", "n", "hit@1", "hit@3", "hit@5", "MRR"], rows),
        "",
        f"Multi-hop coverage: {both} of {len(multi)} multi-hop queries have a passage for both "
        f"facts in the top {evaluation.settings.top_k}.",
        "",
        f"Search latency on the machine that produced this report, including the query "
        f"embedding: median {percentile(latencies, 0.5):.0f} ms, "
        f"p95 {percentile(latencies, 0.95):.0f} ms.",
        "",
    ]


def _strategies(evaluation: Evaluation) -> list[str]:
    if not evaluation.strategies:
        return []
    rows = []
    for run in evaluation.strategies:
        overall, para, keyword = run.metrics(), run.metrics("paraphrase"), run.metrics("keyword")
        rows.append(
            [
                run.variant.name,
                f"{overall.hit_at_1:.3f}",
                f"{overall.hit_at_3:.3f}",
                f"{overall.mrr:.3f}",
                f"{para.hit_at_3:.3f}",
                f"{keyword.hit_at_3:.3f}",
            ]
        )
    grid_rows = [
        [f"weight {weight}"]
        + [
            f"{evaluation.fusion_grid[(weight, k)].hit_at_3:.3f} / "
            f"{evaluation.fusion_grid[(weight, k)].mrr:.3f}"
            for k in FUSION_KS
        ]
        for weight in FUSION_WEIGHTS
    ]
    settings = evaluation.settings
    return [
        "## Dense only versus hybrid",
        "",
        *_table(["Strategy", "hit@1", "hit@3", "MRR", "paraphrase hit@3", "keyword hit@3"], rows),
        "",
        "Fusion sweep: hit@3 / MRR over all in-scope queries, by lexical weight (rows) and "
        "RRF k (columns). The dense list always has weight 1. The defaults are "
        f"weight {settings.sparse_weight} and k={settings.rrf_k}.",
        "",
        *_table(["", *(f"k={k}" for k in FUSION_KS)], grid_rows),
        "",
    ]


def _confidence(evaluation: Evaluation) -> list[str]:
    calibration = evaluation.calibration
    in_effect = calibration.in_effect
    signal_rows = [
        [signal.name, f"{signal.separation:.3f}", "yes" if signal.used else "no"]
        for signal in evaluation.signals
    ]
    sweep_rows = [
        [
            f"{row.threshold:.2f}",
            _pct(row.in_scope_at_or_above),
            "n/a" if row.precision_at_1 is None else _pct(row.precision_at_1),
            _pct(row.out_of_scope_at_or_above),
            _pct(row.out_of_scope_high),
        ]
        for row in calibration.sweep
    ]
    band_rows = [
        [
            label,
            sum(counts.values()),
            counts[ConfidenceBand.HIGH],
            counts[ConfidenceBand.MEDIUM],
            counts[ConfidenceBand.LOW],
        ]
        for label, counts in calibration.bands.items()
    ]
    preset = calibration.preset
    preset_text = (
        f"high {preset.high:.2f}, low {preset.low:.2f}" if preset is not None else "none yet"
    )
    return [
        "## Confidence calibration",
        "",
        "Candidate signals, scored by how well they separate in-scope from out-of-scope "
        "queries (AUC: 1.0 is perfect, 0.5 is chance):",
        "",
        *_table(["Signal", "AUC", "Used"], signal_rows),
        "",
        "Score distribution (best dense cosine among the fused hits):",
        "",
        f"* in-scope: weakest {calibration.weakest_in_scope:.3f}, "
        f"median {calibration.median_in_scope:.3f}",
        f"* out-of-scope, unrelated topics: strongest {calibration.strongest_unrelated:.3f}",
        f"* out-of-scope, all (including near-domain traps): strongest "
        f"{calibration.strongest_out_of_scope:.3f}",
        "",
        "Threshold sweep. For each candidate threshold: the share of in-scope queries at or "
        "above it, how often their top hit is a labelled passage, the share of out-of-scope "
        "queries at or above it on similarity alone, and the share that would actually be "
        "banded high once the novelty cap applies.",
        "",
        *_table(
            [
                "Threshold",
                "In-scope at or above",
                "Top hit right",
                "Out-of-scope at or above",
                "Out-of-scope banded high",
            ],
            sweep_rows,
        ),
        "",
        f"* Suggested by the calibration rules: high {calibration.suggested.high:.2f}, "
        f"low {calibration.suggested.low:.2f}",
        f"* Preset in app/rag/confidence.py for `{evaluation.embedder}`: {preset_text}",
        f"* In effect for this run: high {in_effect.high:.2f}, low {in_effect.low:.2f}",
        "",
        "Effect of the novelty cap. With similarity alone, the lowest high threshold that "
        f"keeps every out-of-scope query out of the high band is "
        f"{calibration.high_floor_similarity_only:.2f}, which leaves "
        f"{_pct(calibration.in_scope_high_similarity_only)} of in-scope queries in high. "
        f"With the cap, the thresholds in effect put {_pct(calibration.in_scope_high_in_effect)} "
        f"of in-scope queries in high and no threshold below "
        f"{max(calibration.high_floor_with_cap, 0.0):.2f} is needed for the out-of-scope set.",
        "",
        "Band distribution with the thresholds in effect:",
        "",
        *_table(["Queries", "n", "high", "medium", "low"], band_rows),
        "",
    ]


def _ablations(evaluation: Evaluation) -> list[str]:
    if not evaluation.ablations:
        return []

    def row(name: str, chunks: int, run: Run) -> list[object]:
        metrics = run.metrics()
        return [
            name,
            chunks,
            f"{metrics.hit_at_1:.3f}",
            f"{metrics.hit_at_3:.3f}",
            f"{metrics.mrr:.3f}",
            f"{run.metrics('tier').hit_at_1:.3f}",
            f"{run.separation():.3f}",
            f"{run.weakest_in_scope():.3f}",
            f"{run.strongest_unrelated():.3f}",
        ]

    rows = [row("default", evaluation.corpus.chunks, evaluation.main)]
    rows.extend(row(item.name, item.chunks, item.run) for item in evaluation.ablations)
    return [
        "## Ablations",
        "",
        "Each row changes one thing from the default. The last two columns are the weakest "
        "in-scope score and the strongest score of an unrelated out-of-scope query: the low "
        "threshold has to fit between them.",
        "",
        *_table(
            [
                "Variant",
                "Chunks",
                "hit@1",
                "hit@3",
                "MRR",
                "tier hit@1",
                "AUC",
                "Weakest in-scope",
                "Strongest unrelated",
            ],
            rows,
        ),
        "",
    ]


def _details(evaluation: Evaluation) -> list[str]:
    main, in_effect = evaluation.main, evaluation.calibration.in_effect
    missed = [o for o in main.in_scope() if o.rank is None or o.rank > 3]
    miss_rows = [
        [o.query.id, o.query.query, "none" if o.rank is None else o.rank, _top_hit(o)]
        for o in missed
    ]
    not_low = [o for o in main.out_of_scope() if band_of(o, in_effect) is not ConfidenceBand.LOW]
    oos_rows = [
        [
            o.query.id,
            o.query.query,
            band_of(o, in_effect).value,
            f"{o.score:.3f}",
            ", ".join(o.novel) or "none",
            _top_hit(o),
        ]
        for o in sorted(not_low, key=lambda o: -o.score)
    ]
    lines = ["## Misses and hard cases", ""]
    if miss_rows:
        lines += [
            "In-scope queries without a labelled passage in the top 3:",
            "",
            *_table(["Id", "Query", "First hit rank", "Top passage returned"], miss_rows),
            "",
        ]
    else:
        lines += ["Every in-scope query has a labelled passage in the top 3.", ""]
    if oos_rows:
        lines += [
            "Out-of-scope queries that are not banded low. These reach the model with a "
            "medium band, so the answer is verified, and the intent step is expected to "
            "decline them:",
            "",
            *_table(
                ["Id", "Query", "Band", "Score", "Novel terms", "Top passage returned"], oos_rows
            ),
            "",
        ]
    return lines


def render(evaluation: Evaluation, *, generated: date | None = None) -> str:
    settings, corpus = evaluation.settings, evaluation.corpus
    kinds = Counter(query.kind for query in evaluation.queries)
    categories = Counter(query.category for query in evaluation.queries)
    tokens = (
        f", largest embedded text {corpus.max_tokens} model tokens"
        if corpus.max_tokens is not None
        else ""
    )
    lines = [
        "# Retrieval evaluation report",
        "",
        "Generated by `uv run python -m evals.run_retrieval` from backend/. Do not edit by "
        "hand: change the code, the corpus, or the golden set and run it again.",
        "",
        f"* Date: {(generated or date.today()).isoformat()}",
        f"* Embedder: `{evaluation.embedder}`",
        f"* Corpus: {corpus.documents} documents, {corpus.chunks} chunks "
        f"(words per chunk: min {corpus.words_min}, median {corpus.words_median}, "
        f"max {corpus.words_max}; {corpus.windowed_sections} sections needed more than one "
        f"window{tokens})",
        f"* Chunking: at most {settings.chunk_size} words, {settings.chunk_overlap} words overlap",
        f"* Retrieval: strategy {settings.strategy}, top_k {settings.top_k}, "
        f"{settings.candidates} candidates per ranking, RRF k={settings.rrf_k}, "
        f"lexical weight {settings.sparse_weight}",
        f"* Golden set: {len(evaluation.queries)} queries, {kinds['in_scope']} in scope and "
        f"{kinds['out_of_scope']} out of scope ("
        + ", ".join(f"{name} {count}" for name, count in sorted(categories.items()))
        + ")",
        "",
        *_quality(evaluation),
        *_strategies(evaluation),
        *_confidence(evaluation),
        *_ablations(evaluation),
        *_details(evaluation),
    ]
    return "\n".join(lines).rstrip() + "\n"
