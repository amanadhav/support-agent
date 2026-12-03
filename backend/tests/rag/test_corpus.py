from __future__ import annotations

from pathlib import Path

import pytest

from app.rag.corpus import VALID_TIERS, CorpusError, load_corpus, parse_document

VALID = """---
title: Sample
doc_id: sample
tier: pro
updated: 2026-01-02
tags: [one, two]
---
# Sample

Body text.
"""


def test_every_policy_has_complete_valid_frontmatter(documents) -> None:
    assert 14 <= len(documents) <= 18
    assert len({doc.doc_id for doc in documents}) == len(documents)
    for doc in documents:
        assert doc.title and doc.tags and doc.body
        assert doc.tier in VALID_TIERS


def test_corpus_has_a_guide_for_each_tier_and_tables(documents) -> None:
    ids = {doc.doc_id for doc in documents}
    assert {"free-tier-guide", "pro-tier-guide", "enterprise-tier-guide"} <= ids
    with_tables = [doc for doc in documents if "|---" in doc.body or "| ---" in doc.body]
    assert len(with_tables) >= 2


@pytest.mark.parametrize(
    "fact",
    ["$49", "$490", "99.95", "14-day", "by 7 days", "60 minutes", "5 to 10 business days", "NIM-"],
)
def test_canonical_facts_appear_in_the_corpus(documents, fact: str) -> None:
    assert any(fact in doc.body for doc in documents), fact


def test_parse_document_reads_fields() -> None:
    doc = parse_document(VALID, source="sample.md")
    assert (doc.doc_id, doc.tier, doc.tags) == ("sample", "pro", ("one", "two"))
    assert doc.updated.isoformat() == "2026-01-02"


def test_windows_line_endings_parse_identically() -> None:
    crlf = VALID.replace("\n", "\r\n")
    assert parse_document(crlf, source="s.md") == parse_document(VALID, source="s.md")


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("tier: pro", "tier: gold", "tier"),
        ("doc_id: sample", "doc_id: Bad Id", "doc_id"),
        ("updated: 2026-01-02", "updated: yesterday", "updated"),
        ("tags: [one, two]", "tags: one", "tags"),
        ("tags: [one, two]", "tags: [one, one]", "duplicate"),
        ("title: Sample\n", "", "missing"),
        ("tier: pro\n", "tier: pro\nowner: me\n", "unknown"),
    ],
)
def test_invalid_frontmatter_is_rejected_with_the_file_name(
    old: str, new: str, message: str
) -> None:
    with pytest.raises(CorpusError, match=message) as error:
        parse_document(VALID.replace(old, new), source="bad.md")
    assert "bad.md" in str(error.value)


def test_missing_frontmatter_is_rejected() -> None:
    with pytest.raises(CorpusError, match="frontmatter"):
        parse_document("# Just a heading\n", source="x.md")


def test_duplicate_doc_ids_and_empty_directories_fail(tmp_path: Path) -> None:
    with pytest.raises(CorpusError, match="no policy documents"):
        load_corpus(tmp_path)
    with pytest.raises(CorpusError, match="not found"):
        load_corpus(tmp_path / "missing")
    (tmp_path / "a.md").write_text(VALID, encoding="utf-8")
    (tmp_path / "b.md").write_text(VALID, encoding="utf-8")
    with pytest.raises(CorpusError, match="duplicate doc_id"):
        load_corpus(tmp_path)
