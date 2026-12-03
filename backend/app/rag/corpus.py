"""Loads the policy knowledge base: markdown files with a small frontmatter block.

    ---
    title: Refunds and cancellations
    doc_id: refunds-and-cancellations
    tier: all
    updated: 2026-11-17
    tags: [refunds, cancellation, billing]
    ---

Loading is strict on purpose. A document with a missing field, an unknown tier, or a
duplicate id fails the ingest with a message that names the file, because a silently
mis-tagged policy would be served to the wrong customers by the tier filter.

The frontmatter grammar is a deliberate subset of YAML (scalar `key: value` lines and one
inline list) so the loader needs no YAML dependency and cannot be surprised by YAML typing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from app.contracts.domain import Tier

TIER_ALL = "all"
VALID_TIERS: frozenset[str] = frozenset({TIER_ALL, *(tier.value for tier in Tier)})
REQUIRED_FIELDS: tuple[str, ...] = ("title", "doc_id", "tier", "updated", "tags")

_FRONTMATTER = re.compile(r"\A---\n(?P<meta>.*?)\n---\n(?P<body>.*)\Z", re.DOTALL)
_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


class CorpusError(ValueError):
    """A policy document is malformed or the corpus as a whole is inconsistent."""


@dataclass(frozen=True, slots=True)
class PolicyDocument:
    doc_id: str
    title: str
    tier: str  # "all" or a Tier value
    updated: date
    tags: tuple[str, ...]
    body: str  # markdown after the frontmatter
    source: str  # file name, for error messages and the ingest report


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _parse_meta(block: str, *, source: str) -> dict[str, str]:
    meta: dict[str, str] = {}
    for number, line in enumerate(block.splitlines(), start=2):
        if not line.strip():
            continue
        key, separator, value = line.partition(":")
        if not separator or not key.strip():
            raise CorpusError(f"{source}:{number}: expected 'key: value', got {line!r}")
        key = key.strip()
        if key in meta:
            raise CorpusError(f"{source}:{number}: duplicate frontmatter key {key!r}")
        meta[key] = _unquote(value.strip())
    return meta


def _parse_tags(raw: str, *, source: str) -> tuple[str, ...]:
    if not (raw.startswith("[") and raw.endswith("]")):
        raise CorpusError(f"{source}: tags must be an inline list like [billing, refunds]")
    tags = tuple(_unquote(tag.strip()) for tag in raw[1:-1].split(",") if tag.strip())
    if not tags:
        raise CorpusError(f"{source}: tags must not be empty")
    for tag in tags:
        if not _SLUG.fullmatch(tag):
            raise CorpusError(f"{source}: tag {tag!r} must be lower-case words joined by hyphens")
    if len(set(tags)) != len(tags):
        raise CorpusError(f"{source}: tags contain a duplicate")
    return tags


def parse_document(text: str, *, source: str) -> PolicyDocument:
    """Parse one policy file. Raises CorpusError with the file name on any problem."""
    # Line endings are normalised so chunk hashes are identical on Windows and Linux checkouts.
    normalised = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")
    match = _FRONTMATTER.match(normalised)
    if match is None:
        raise CorpusError(f"{source}: missing frontmatter block delimited by '---' lines")
    meta = _parse_meta(match.group("meta"), source=source)

    missing = [name for name in REQUIRED_FIELDS if not meta.get(name)]
    if missing:
        raise CorpusError(f"{source}: missing frontmatter field(s): {', '.join(missing)}")
    unknown = sorted(set(meta) - set(REQUIRED_FIELDS))
    if unknown:
        raise CorpusError(f"{source}: unknown frontmatter field(s): {', '.join(unknown)}")

    doc_id = meta["doc_id"]
    if not _SLUG.fullmatch(doc_id):
        raise CorpusError(f"{source}: doc_id {doc_id!r} must be lower-case words joined by hyphens")
    tier = meta["tier"]
    if tier not in VALID_TIERS:
        raise CorpusError(f"{source}: tier {tier!r} is not one of {sorted(VALID_TIERS)}")
    try:
        updated = date.fromisoformat(meta["updated"])
    except ValueError as exc:
        raise CorpusError(f"{source}: updated must be an ISO date (YYYY-MM-DD)") from exc

    body = match.group("body").strip()
    if not body:
        raise CorpusError(f"{source}: document has no content after the frontmatter")
    return PolicyDocument(
        doc_id=doc_id,
        title=meta["title"],
        tier=tier,
        updated=updated,
        tags=_parse_tags(meta["tags"], source=source),
        body=body,
        source=source,
    )


def load_corpus(directory: Path) -> list[PolicyDocument]:
    """Load every `*.md` file in `directory`, ordered by file name for reproducible indexing."""
    if not directory.is_dir():
        raise CorpusError(f"policy directory not found: {directory}")
    documents = [
        parse_document(path.read_text(encoding="utf-8"), source=path.name)
        for path in sorted(directory.glob("*.md"), key=lambda p: p.name)
    ]
    if not documents:
        raise CorpusError(f"no policy documents (*.md) found in {directory}")

    seen: dict[str, str] = {}
    for document in documents:
        if document.doc_id in seen:
            raise CorpusError(
                f"duplicate doc_id {document.doc_id!r} in {seen[document.doc_id]} "
                f"and {document.source}"
            )
        seen[document.doc_id] = document.source
    return documents
