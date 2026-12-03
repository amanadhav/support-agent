from __future__ import annotations

import asyncio

import pytest

from app.rag.settings import RagSettings
from evals.dataset import load_golden
from evals.harness import evaluate
from evals.run_retrieval import MIN_HIT_AT_3, quality_problems


@pytest.mark.slow
def test_real_model_meets_the_quality_floor() -> None:
    evaluation = asyncio.run(evaluate(load_golden(), RagSettings(), full=False))
    assert evaluation.main.metrics().hit_at_3 >= MIN_HIT_AT_3
    assert quality_problems(evaluation) == []
