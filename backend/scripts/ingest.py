"""Build or rebuild the policy index, print its stats, and probe a query.

Run from backend/:

    uv run python -m scripts.ingest                        # build the index if it is stale
    uv run python -m scripts.ingest --force                # rebuild even when up to date
    uv run python -m scripts.ingest --probe "refund window for pro" --tier pro

The index is also built on demand when the API starts, so this script is for operators:
warming a remote Qdrant, checking what a corpus change does, or trying a query without
the rest of the agent. The embedded on-disk store allows one process per directory, so
stop the API server first or set QDRANT_URL.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections import Counter

from app.contracts.domain import Tier
from app.contracts.interfaces import RetrievalError
from app.rag.chunking import chunk_corpus
from app.rag.corpus import CorpusError, load_corpus
from app.rag.factory import build_retriever, chunking_params
from app.rag.settings import RagSettings

PREVIEW_CHARS = 110


def corpus_stats(settings: RagSettings) -> str:
    chunks = chunk_corpus(load_corpus(settings.policies_dir), chunking_params(settings))
    per_tier = Counter(chunk.tier for chunk in chunks)
    words = [chunk.words for chunk in chunks]
    tiers = ", ".join(f"{tier}={count}" for tier, count in sorted(per_tier.items()))
    return (
        f"corpus: {len({c.doc_id for c in chunks})} documents, {len(chunks)} chunks "
        f"({tiers}); words per chunk min {min(words)}, max {max(words)}, "
        f"mean {sum(words) / len(words):.0f}"
    )


async def probe(settings: RagSettings, query: str, tier: Tier | None, force: bool) -> None:
    retriever = build_retriever(settings, force_reindex=force)
    try:
        health = await retriever.health()
        print(
            f"index: {health['status']}, {health.get('chunks')} chunks, "
            f"mode={health['mode']}, embedder={health['embedder']}"
        )
        if not query:
            return
        result = await retriever.search(query, tier=tier)
        confidence = result.confidence
        print(f"\nquery: {query!r} tier={result.tier_filter} strategy={result.strategy}")
        print(f"confidence: {confidence.band.value} ({confidence.score:.3f}): {confidence.reason}")
        for hit in result.hits:
            preview = " ".join(hit.text.split())[:PREVIEW_CHARS]
            print(
                f"  {hit.rank}. {hit.doc_id} > {hit.section} [{hit.tier}] "
                f"dense={hit.dense_score} sparse={hit.sparse_score}\n     {preview}"
            )
    finally:
        retriever.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--force", action="store_true", help="rebuild even when up to date")
    parser.add_argument("--probe", default="", help="run this query after indexing")
    parser.add_argument("--tier", choices=[tier.value for tier in Tier], default=None)
    parser.add_argument("--provider", choices=["fastembed", "hash", "openai"], default=None)
    args = parser.parse_args(argv)

    settings = RagSettings(**({"embeddings_provider": args.provider} if args.provider else {}))
    try:
        print(corpus_stats(settings))
        tier = Tier(args.tier) if args.tier else None
        asyncio.run(probe(settings, args.probe, tier, args.force))
    except (CorpusError, RetrievalError) as exc:
        print(f"ingest failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
