"""Markdown-aware chunking for the policy knowledge base.

A chunk is the unit that is embedded, retrieved, shown to the model, and cited in a trace,
so its boundaries decide what the agent can ground an answer on. The choices, in order:

1. Headings first. A policy handbook is written as short sections that each state one rule
   with its conditions and exceptions ("Refund windows by plan", "Account lockout"). The
   section is therefore the natural semantic unit, and every heading (any level) starts a
   new chunk. Fixed-size windows over the raw text would cut rules away from their
   exceptions and blend the end of one policy into the start of the next.
   Trade-off: chunk sizes are uneven, from one sentence to the maximum.

2. A size cap, applied only where needed. Sections longer than `max_words` (default 200)
   are windowed. 200 words is roughly 260 to 300 word pieces, which with the breadcrumb
   stays well inside the 512 token input of bge-small, so no passage is silently truncated
   by the embedding model. It is also small enough that one chunk covers one topic: an
   embedding is a single vector, and a long multi-topic passage matches every question
   about it weakly. Trade-off: a larger cap gives the answering model more context per hit,
   a smaller cap gives sharper matches. evals/report.md measures 120, 200, and 320 words.

3. Windows never cut a sentence, a list item, or a table. A window is packed from whole
   units: sentences of a paragraph, top-level list items (with their nested lines), and
   whole tables or code blocks. A sentence that introduces a list or table (it ends with a
   colon) stays attached to the first unit it introduces, so "These actions need the PIN:"
   is never separated from the actions. Trade-off: a single unit longer than the cap, such
   as a very large table, is emitted whole and exceeds the cap. A test keeps the shipped
   corpus free of such units.

4. Overlap of whole units. Consecutive windows of one section share the trailing units of
   the previous window, up to `overlap_words` (default 36, 18 percent of the cap). A rule
   and the sentence that qualifies it then appear together in at least one chunk even when
   the boundary falls between them. Trade-off: duplicated text in the index. Overlap is
   therefore capped, never crosses a section boundary (sections are self-contained), and
   is skipped when the boundary unit alone is larger than the budget.

5. Short lead-ins travel with what they introduce. A section whose text is only a short
   introduction to its subsections (under `lead_in_words`, default 40), such as the
   paragraph under the document title, is merged into its first subsection. On its own it
   would be a vague chunk that matches many questions and answers none.

6. Breadcrumbs for the embedding, clean text for display. The text that is embedded and
   lexically indexed is prefixed with "Document title > Section > Subsection". A sentence
   like "It lasts 30 minutes" only means something under "Account security > Account
   lockout", and the heading words are often exactly the words a customer uses. The stored
   display text stays clean so the model and the user see the passage as written.
   evals/report.md measures retrieval with and without the breadcrumb.

7. Stable ids. A chunk id is `<doc_id>-<position>-<hash>`, where the hash covers the
   embedded text. Re-ingesting unchanged documents yields identical ids, so an upsert is
   idempotent and a trace recorded last week still points at the same passage. Editing a
   passage changes its hash, which makes stale citations detectable instead of silently
   pointing at different text.

Sizes are counted in words, not model tokens, so the chunker has no tokenizer dependency
and behaves the same for every embedder.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from itertools import groupby
from typing import Literal

from .corpus import PolicyDocument

DEFAULT_MAX_WORDS = 200
DEFAULT_OVERLAP_WORDS = 36
DEFAULT_LEAD_IN_WORDS = 40
OVERVIEW_SECTION = "Overview"
BREADCRUMB_SEPARATOR = " > "

BlockKind = Literal["paragraph", "list", "table", "code"]

_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_LIST_ITEM = re.compile(r"^(?:[-*+]|\d{1,3}[.)])[ \t]+\S")
_FENCE = re.compile(r"^(```|~~~)")
# A sentence ends at ., !, or ? (plus closing quotes or brackets) when whitespace and then
# an upper-case letter, a digit, or an opening quote or bracket follow.
_SENTENCE_BOUNDARY = re.compile(r"([.!?][\"')\]]*)\s+(?=[\"'(\[]?[A-Z0-9])")
_ABBREVIATIONS = frozenset(
    {"e.g.", "i.e.", "etc.", "vs.", "approx.", "no.", "inc.", "ltd.", "mr.", "ms.", "dr.", "st."}
)


@dataclass(frozen=True, slots=True)
class ChunkingParams:
    max_words: int = DEFAULT_MAX_WORDS
    overlap_words: int = DEFAULT_OVERLAP_WORDS
    lead_in_words: int = DEFAULT_LEAD_IN_WORDS
    breadcrumbs: bool = True  # switched off only by the eval ablation

    def __post_init__(self) -> None:
        if self.max_words < 1:
            raise ValueError("max_words must be positive")
        if not 0 <= self.overlap_words < self.max_words:
            raise ValueError("overlap_words must be at least 0 and less than max_words")
        if self.lead_in_words < 0:
            raise ValueError("lead_in_words must not be negative")


@dataclass(frozen=True, slots=True)
class Chunk:
    chunk_id: str
    doc_id: str
    title: str
    section: str  # heading path below the title, for example "Refunds > Timing"
    tier: str
    tags: tuple[str, ...]
    position: int  # 0-based order of the chunk within its document
    text: str  # clean markdown, shown to the model and the user
    embed_text: str  # breadcrumb plus text: what is embedded and lexically indexed
    words: int

    @property
    def breadcrumb(self) -> str:
        return BREADCRUMB_SEPARATOR.join((self.title, self.section))


@dataclass(frozen=True, slots=True)
class _Block:
    kind: BlockKind
    parts: tuple[str, ...]  # sentences, list items, or one table or code block


@dataclass(slots=True)
class _Section:
    path: tuple[str, ...]  # headings below the document title
    blocks: list[_Block] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _Unit:
    """The smallest piece a window is built from. Never split."""

    text: str
    words: int
    kind: BlockKind
    block: int  # index of the source block, used to rebuild paragraphs and lists


def count_words(text: str) -> int:
    """Whitespace tokens that contain a letter or digit, so table pipes and rules are free."""
    return sum(1 for token in text.split() if any(char.isalnum() for char in token))


def split_sentences(text: str) -> list[str]:
    sentences: list[str] = []
    start = 0
    for match in _SENTENCE_BOUNDARY.finditer(text):
        candidate = text[start : match.end(1)]
        last_token = candidate.rsplit(None, 1)[-1].lower()
        if last_token in _ABBREVIATIONS:
            continue
        sentences.append(candidate.strip())
        start = match.end()
    tail = text[start:].strip()
    if tail:
        sentences.append(tail)
    return sentences


# --------------------------------------------------------------------------- parsing


def _is_block_start(line: str) -> bool:
    return bool(_HEADING.match(line) or _FENCE.match(line) or line.lstrip().startswith("|"))


def _read_list(lines: Sequence[str], start: int) -> tuple[_Block, int]:
    """Read a list. Each top-level item keeps its nested items and continuation lines."""
    items: list[str] = []
    index = start
    while index < len(lines):
        line = lines[index].rstrip()
        if not line.strip():
            break
        if _LIST_ITEM.match(line):
            items.append(line)
        elif line[0] in " \t":
            items[-1] += "\n" + line
        elif _is_block_start(line):
            break
        else:
            items[-1] += " " + line.strip()
        index += 1
    return _Block("list", tuple(items)), index


def _read_fence(lines: Sequence[str], start: int, fence: str) -> tuple[_Block, int]:
    index = start + 1
    while index < len(lines) and not lines[index].startswith(fence):
        index += 1
    end = min(index + 1, len(lines))
    return _Block("code", ("\n".join(lines[start:end]),)), end


def _parse_sections(body: str) -> list[_Section]:
    """Split a markdown body into heading-delimited sections of typed blocks."""
    lines = body.split("\n")
    sections = [_Section(path=())]
    stack: list[tuple[int, str]] = []  # open headings below the title: (level, text)
    paragraph: list[str] = []

    def flush_paragraph() -> None:
        if paragraph:
            sentences = split_sentences(" ".join(paragraph))
            sections[-1].blocks.append(_Block("paragraph", tuple(sentences)))
            paragraph.clear()

    index = 0
    while index < len(lines):
        line = lines[index].rstrip()
        fence = _FENCE.match(line)
        heading = _HEADING.match(line)
        if fence:
            flush_paragraph()
            block, index = _read_fence(lines, index, fence.group(1))
            sections[-1].blocks.append(block)
        elif heading:
            flush_paragraph()
            level = len(heading.group(1))
            # The level 1 heading repeats the document title, so it opens the overview.
            while stack and (level == 1 or stack[-1][0] >= level):
                stack.pop()
            if level > 1:
                stack.append((level, heading.group(2).strip()))
            sections.append(_Section(path=tuple(text for _, text in stack)))
            index += 1
        elif not line.strip():
            flush_paragraph()
            index += 1
        elif line.lstrip().startswith("|"):
            flush_paragraph()
            end = index
            while end < len(lines) and lines[end].lstrip().startswith("|"):
                end += 1
            table = "\n".join(row.strip() for row in lines[index:end])
            sections[-1].blocks.append(_Block("table", (table,)))
            index = end
        elif _LIST_ITEM.match(line):
            flush_paragraph()
            block, index = _read_list(lines, index)
            sections[-1].blocks.append(block)
        else:
            paragraph.append(line.strip())
            index += 1
    flush_paragraph()
    return sections


def _block_words(blocks: Iterable[_Block]) -> int:
    return sum(count_words(part) for block in blocks for part in block.parts)


def _merge_lead_ins(sections: Sequence[_Section], lead_in_words: int) -> list[_Section]:
    """Fold a short introduction into the first subsection it introduces."""
    merged: list[_Section] = []
    carried: list[_Block] = []
    for index, section in enumerate(sections):
        blocks = carried + section.blocks
        carried = []
        following = sections[index + 1] if index + 1 < len(sections) else None
        introduces_next = (
            following is not None
            and len(following.path) > len(section.path)
            and following.path[: len(section.path)] == section.path
        )
        if blocks and introduces_next and _block_words(blocks) < lead_in_words:
            carried = blocks
        elif blocks:
            merged.append(_Section(path=section.path, blocks=blocks))
    return merged


# --------------------------------------------------------------------------- windowing


def _atoms(blocks: Sequence[_Block]) -> list[tuple[_Unit, ...]]:
    """Units grouped into indivisible packing atoms.

    An atom is one unit, or a lead-in sentence glued to the first unit it introduces.
    """
    units = [
        _Unit(text=part, words=count_words(part), kind=block.kind, block=number)
        for number, block in enumerate(blocks)
        for part in block.parts
    ]
    atoms: list[tuple[_Unit, ...]] = []
    index = 0
    while index < len(units):
        unit = units[index]
        following = units[index + 1] if index + 1 < len(units) else None
        introduces = (
            unit.kind == "paragraph"
            and unit.text.endswith(":")
            and following is not None
            and following.block != unit.block
            and following.kind != "paragraph"
        )
        if introduces and following is not None:
            atoms.append((unit, following))
            index += 2
        else:
            atoms.append((unit,))
            index += 1
    return atoms


def _atom_words(atoms: Iterable[tuple[_Unit, ...]]) -> int:
    return sum(unit.words for atom in atoms for unit in atom)


def _overlap_tail(
    window: Sequence[tuple[_Unit, ...]], overlap_words: int
) -> list[tuple[_Unit, ...]]:
    """The longest run of trailing atoms that fits in the overlap budget."""
    tail: list[tuple[_Unit, ...]] = []
    used = 0
    for atom in reversed(window):
        words = _atom_words((atom,))
        if used + words > overlap_words:
            break
        tail.insert(0, atom)
        used += words
    return tail


def _pack(
    atoms: Sequence[tuple[_Unit, ...]], max_words: int, overlap_words: int
) -> list[list[_Unit]]:
    """Greedily pack atoms into windows of at most `max_words`, with whole-unit overlap."""
    windows: list[list[tuple[_Unit, ...]]] = []
    current: list[tuple[_Unit, ...]] = []
    for atom in atoms:
        if current and _atom_words(current) + _atom_words((atom,)) > max_words:
            windows.append(current)
            tail = _overlap_tail(current, overlap_words)
            # Progress beats overlap: drop the overlap when it leaves no room for new text.
            fits = _atom_words(tail) + _atom_words((atom,)) <= max_words
            current = list(tail) if fits else []
        current.append(atom)
    if current:
        windows.append(current)
    return [[unit for atom in window for unit in atom] for window in windows]


def _render(units: Sequence[_Unit]) -> str:
    """Rebuild markdown: sentences rejoin into paragraphs, list items into lists."""
    blocks: list[str] = []
    for _, group in groupby(units, key=lambda unit: unit.block):
        members = list(group)
        joiner = " " if members[0].kind == "paragraph" else "\n"
        blocks.append(joiner.join(unit.text for unit in members))
    return "\n\n".join(blocks)


# --------------------------------------------------------------------------- public API


def chunk_document(document: PolicyDocument, params: ChunkingParams | None = None) -> list[Chunk]:
    params = params or ChunkingParams()
    sections = _merge_lead_ins(_parse_sections(document.body), params.lead_in_words)
    chunks: list[Chunk] = []
    for section in sections:
        name = BREADCRUMB_SEPARATOR.join(section.path) or OVERVIEW_SECTION
        breadcrumb = BREADCRUMB_SEPARATOR.join((document.title, name))
        for window in _pack(_atoms(section.blocks), params.max_words, params.overlap_words):
            text = _render(window)
            embed_text = f"{breadcrumb}\n\n{text}" if params.breadcrumbs else text
            position = len(chunks)
            digest = hashlib.sha256(embed_text.encode("utf-8")).hexdigest()[:8]
            chunks.append(
                Chunk(
                    chunk_id=f"{document.doc_id}-{position:02d}-{digest}",
                    doc_id=document.doc_id,
                    title=document.title,
                    section=name,
                    tier=document.tier,
                    tags=document.tags,
                    position=position,
                    text=text,
                    embed_text=embed_text,
                    words=sum(unit.words for unit in window),
                )
            )
    return chunks


def chunk_corpus(
    documents: Iterable[PolicyDocument], params: ChunkingParams | None = None
) -> list[Chunk]:
    return [chunk for document in documents for chunk in chunk_document(document, params)]
