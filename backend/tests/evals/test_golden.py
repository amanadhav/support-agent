from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.rag.chunking import chunk_corpus
from app.rag.corpus import load_corpus
from app.rag.settings import RagSettings
from evals.dataset import GOLDEN_PATH, GoldenQuery, load_golden


@pytest.fixture(scope="module")
def golden() -> list[GoldenQuery]:
    return load_golden(GOLDEN_PATH)


def test_golden_set_meets_the_size_requirements(golden) -> None:
    assert len(golden) >= 45
    assert sum(not q.in_scope for q in golden) >= 14
    categories = {q.category for q in golden}
    assert {"direct", "paraphrase", "tier", "multi_hop", "prompt_injection", "near_domain"} <= (
        categories
    )


def test_expected_passages_exist_in_the_corpus(golden) -> None:
    chunks = chunk_corpus(load_corpus(RagSettings().policies_dir))
    sections = {(chunk.doc_id, chunk.section) for chunk in chunks}
    docs = {doc_id for doc_id, _ in sections}
    for query in golden:
        for ref in query.relevant:
            assert ref.doc_id in docs, f"{query.id}: unknown doc {ref.doc_id}"
            if ref.section is not None:
                assert (ref.doc_id, ref.section) in sections, f"{query.id}: {ref}"


def test_in_scope_queries_without_passages_are_rejected() -> None:
    with pytest.raises(ValidationError):
        GoldenQuery(id="x", query="q", kind="in_scope", category="direct")


def test_out_of_scope_queries_with_passages_are_rejected() -> None:
    with pytest.raises(ValidationError):
        GoldenQuery.model_validate(
            {
                "id": "x",
                "query": "q",
                "kind": "out_of_scope",
                "category": "coding",
                "expected": [{"doc_id": "a"}],
            }
        )


def test_duplicate_ids_are_rejected(tmp_path) -> None:
    line = '{"id": "a", "query": "q", "kind": "out_of_scope", "category": "coding"}\n'
    path = tmp_path / "g.jsonl"
    path.write_text(line * 2, encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        load_golden(path)
