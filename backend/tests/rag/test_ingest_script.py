from __future__ import annotations

from scripts.ingest import corpus_stats, main


def test_corpus_stats_summarises_documents_and_tiers(settings) -> None:
    line = corpus_stats(settings)
    assert line.startswith("corpus: ") and " documents, " in line
    assert "all=" in line and "enterprise=" in line


def test_ingest_builds_the_index_and_probes_a_query(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("RAG_QDRANT_PATH", str(tmp_path / "q"))
    code = main(["--provider", "hash", "--probe", "refund window pro", "--tier", "pro"])
    out = capsys.readouterr().out
    assert code == 0
    assert "index: ok" in out
    assert "confidence:" in out and "1. " in out


def test_ingest_reports_a_broken_corpus(tmp_path, monkeypatch, capsys) -> None:
    (tmp_path / "bad.md").write_text("no frontmatter", encoding="utf-8")
    monkeypatch.setenv("RAG_POLICIES_DIR", str(tmp_path))
    assert main(["--provider", "hash"]) == 1
    assert "ingest failed" in capsys.readouterr().err
