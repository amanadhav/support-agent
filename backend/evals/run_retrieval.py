"""Evaluate retrieval on the golden set and write evals/report.md.

Run from backend/:

    uv run python -m evals.run_retrieval                    # real model, full report
    uv run python -m evals.run_retrieval --quick            # skip sweeps and ablations
    uv run python -m evals.run_retrieval --provider hash --output /tmp/hash.md
    uv run python -m evals.run_retrieval --check            # exit 1 below the quality floor

The report covers hit@1, hit@3, MRR, a dense-only versus hybrid comparison, the fusion
sweep, the confidence signals, a threshold sweep with suggested thresholds, the band
distribution for in-scope and out-of-scope queries, and the chunking ablations. The
presets in app/rag/confidence.py are set from the "Suggested" line of this report.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from app.contracts.domain import ConfidenceBand
from app.rag.settings import RagSettings

from .dataset import GOLDEN_PATH, load_golden
from .harness import Evaluation, evaluate
from .report import render

REPORT_PATH = Path(__file__).resolve().parent / "report.md"
MIN_HIT_AT_3 = 0.90


def quality_problems(evaluation: Evaluation) -> list[str]:
    """Reasons the run is below the quality floor. Empty means it passes."""
    problems: list[str] = []
    hit_at_3 = evaluation.main.metrics().hit_at_3
    if hit_at_3 < MIN_HIT_AT_3:
        problems.append(f"in-scope hit@3 is {hit_at_3:.3f}, the floor is {MIN_HIT_AT_3:.2f}")
    high = evaluation.calibration.bands["out of scope (all)"][ConfidenceBand.HIGH]
    if high:
        problems.append(f"{high} out-of-scope queries are in the high confidence band")
    return problems


def summary(evaluation: Evaluation) -> str:
    metrics, calibration = evaluation.main.metrics(), evaluation.calibration
    bands = calibration.bands
    return (
        f"{evaluation.embedder}: hit@1 {metrics.hit_at_1:.3f}, hit@3 {metrics.hit_at_3:.3f}, "
        f"MRR {metrics.mrr:.3f} over {metrics.queries} in-scope queries. "
        f"Thresholds high {calibration.in_effect.high:.2f} low {calibration.in_effect.low:.2f} "
        f"(suggested {calibration.suggested.high:.2f} / {calibration.suggested.low:.2f}). "
        f"In-scope bands {_counts(bands['in scope'])}, "
        f"out-of-scope bands {_counts(bands['out of scope (all)'])}."
    )


def _counts(bands: dict[ConfidenceBand, int]) -> str:
    return "/".join(str(bands[band]) for band in ConfidenceBand) + " (high/medium/low)"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--provider", choices=["fastembed", "hash", "openai"], default=None)
    parser.add_argument("--model", default=None, help="embedding model name")
    parser.add_argument("--golden", type=Path, default=GOLDEN_PATH)
    parser.add_argument("--output", type=Path, default=REPORT_PATH)
    parser.add_argument("--no-write", action="store_true", help="print the summary only")
    parser.add_argument("--quick", action="store_true", help="skip sweeps and ablations")
    parser.add_argument("--check", action="store_true", help="fail below the quality floor")
    args = parser.parse_args(argv)

    overrides = {
        name: value
        for name, value in (("embeddings_provider", args.provider), ("embedding_model", args.model))
        if value is not None
    }
    settings = RagSettings(**overrides)
    evaluation = asyncio.run(evaluate(load_golden(args.golden), settings, full=not args.quick))

    print(summary(evaluation))
    if not args.no_write:
        args.output.write_text(render(evaluation), encoding="utf-8", newline="\n")
        print(f"report written to {args.output}")
    problems = quality_problems(evaluation)
    for problem in problems:
        print(f"quality floor: {problem}", file=sys.stderr)
    return 1 if args.check and problems else 0


if __name__ == "__main__":
    sys.exit(main())
