from __future__ import annotations

import re
from datetime import date

import pytest

from app.rag.chunking import ChunkingParams, chunk_document, count_words, split_sentences
from app.rag.corpus import PolicyDocument


def make_doc(body: str, doc_id: str = "demo") -> PolicyDocument:
    return PolicyDocument(
        doc_id=doc_id,
        title="Demo Policy",
        tier="pro",
        updated=date(2026, 1, 1),
        tags=("demo",),
        body=body,
        source="demo.md",
    )


def test_every_document_yields_chunks(documents, params) -> None:
    for doc in documents:
        assert chunk_document(doc, params), doc.doc_id


def test_size_bound_holds_across_the_corpus(chunks, params) -> None:
    assert max(chunk.words for chunk in chunks) <= params.max_words


def test_ids_are_unique_stable_and_content_addressed(documents, params) -> None:
    first = [c for d in documents for c in chunk_document(d, params)]
    second = [c for d in documents for c in chunk_document(d, params)]
    assert [c.chunk_id for c in first] == [c.chunk_id for c in second]
    assert len({c.chunk_id for c in first}) == len(first)
    for chunk in first:
        assert chunk.chunk_id.startswith(f"{chunk.doc_id}-{chunk.position:02d}-")


def test_editing_a_section_changes_only_its_chunk_hash() -> None:
    body = "# Demo Policy\n\n## A\n\nFirst section text.\n\n## B\n\nSecond section text.\n"
    before = chunk_document(make_doc(body))
    after = chunk_document(make_doc(body.replace("Second section", "Changed section")))
    assert before[0].chunk_id == after[0].chunk_id
    assert before[1].chunk_id != after[1].chunk_id


def test_breadcrumb_is_embedded_but_not_displayed() -> None:
    body = "# Demo Policy\n\n## Refunds\n\n### Timing\n\nRefunds take five days.\n"
    (chunk,) = chunk_document(make_doc(body))
    assert chunk.section == "Refunds > Timing"
    assert chunk.embed_text.startswith("Demo Policy > Refunds > Timing\n\n")
    assert "Demo Policy >" not in chunk.text
    assert chunk.text == "Refunds take five days."


def test_breadcrumbs_can_be_disabled() -> None:
    body = "# Demo Policy\n\n## A\n\nSome text here.\n"
    (chunk,) = chunk_document(make_doc(body), ChunkingParams(breadcrumbs=False))
    assert chunk.embed_text == chunk.text


def test_metadata_is_copied_from_the_document(chunks, documents) -> None:
    by_id = {d.doc_id: d for d in documents}
    for chunk in chunks:
        doc = by_id[chunk.doc_id]
        assert (chunk.title, chunk.tier, chunk.tags) == (doc.title, doc.tier, doc.tags)


def test_long_sections_are_windowed_on_sentence_boundaries_with_overlap() -> None:
    sentences = [f"Sentence number {i} explains one detail of the policy." for i in range(60)]
    body = "# Demo Policy\n\n## Long\n\n" + " ".join(sentences) + "\n"
    chunks = chunk_document(make_doc(body), ChunkingParams(max_words=50, overlap_words=10))
    assert len(chunks) > 3
    for chunk in chunks:
        assert chunk.words <= 50
        assert chunk.text.endswith(".")
        assert re.match(r"Sentence number \d+", chunk.text)
    for previous, current in zip(chunks, chunks[1:], strict=False):
        assert split_sentences(previous.text)[-1] in current.text


def test_list_items_are_never_split() -> None:
    items = [f"- Item {i} has a few words about the rule" for i in range(30)]
    body = "# Demo Policy\n\n## Rules\n\nThe rules are:\n\n" + "\n".join(items) + "\n"
    chunks = chunk_document(make_doc(body), ChunkingParams(max_words=40, overlap_words=8))
    assert len(chunks) > 1
    seen = [line for chunk in chunks for line in chunk.text.splitlines() if line.startswith("- ")]
    assert set(seen) == set(items)


def test_a_table_stays_whole_even_when_it_exceeds_the_bound() -> None:
    rows = "\n".join(f"| row {i} | value {i} | note {i} |" for i in range(25))
    table = f"| a | b | c |\n|---|---|---|\n{rows}"
    body = f"# Demo Policy\n\n## Limits\n\nIntro sentence.\n\n{table}\n"
    chunks = chunk_document(make_doc(body), ChunkingParams(max_words=40, overlap_words=8))
    holders = [chunk for chunk in chunks if "|---|" in chunk.text]
    assert len(holders) == 1
    assert table in holders[0].text


def test_invalid_params_are_rejected() -> None:
    with pytest.raises(ValueError):
        ChunkingParams(max_words=0)
    with pytest.raises(ValueError):
        ChunkingParams(max_words=50, overlap_words=50)


def test_count_words_ignores_markdown_spacing() -> None:
    assert count_words("one  two\nthree") == 3
