"""Pure-Python sparse encoder for the lexical half of hybrid retrieval.

Dense embeddings match meaning but blur exact strings: plan names, "SCIM", "P1", a charge
id, "read-only". A lexical ranking over the same chunks catches those, and it needs no
model at all. The encoder produces BM25-style sparse vectors for Qdrant:

* Tokenise: lower-case runs of letters and digits. Identifiers joined by an underscore
  ("ch_80012") stay one token so an id is matched as a whole.
* Stop words are dropped, including the fragments that contractions leave behind
  ("what's" tokenises to "what" and "s"). They carry no topic and would dominate overlap.
* Light stemming: plural, -ing, -ed, -ly, -ation, and -ion endings are folded so "refund",
  "refunds", and "refunded" share a term. It is deliberately not a full Porter stemmer:
  the dense vector already handles looser paraphrase, and aggressive stemming conflates
  unrelated words. The only requirement is that queries and passages go through the same
  function.
* Each term is hashed to a 32-bit id. There is no vocabulary to persist or keep in sync
  with the index. Two terms collide with probability about n^2 / 2^33, negligible for a
  few thousand distinct terms, and a collision only merges two weights.
* Passage weights are BM25 term-frequency saturation with length normalisation:
  tf * (k1 + 1) / (tf + k1 * (1 - b + b * len / avg_len)). Repeating a word five times does
  not make a passage five times more relevant, and long passages are not favoured.
* Query weights are 1 per distinct term.

The inverse document frequency part of BM25 is not computed here. The collection's sparse
vector is created with Qdrant's IDF modifier, so the server (and the embedded local mode)
multiplies each matching term by its IDF from live collection statistics.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

_TOKEN = re.compile(r"[a-z0-9]+(?:_[a-z0-9]+)*")
_VOWELS = frozenset("aeiou")

# One readable block of words beats a 150 element list literal, hence the split.
_STOP_WORD_TEXT = """
    a about above after again all also am an and any are as at be because been before being
    below between both but by can could did do does doing down during each few for from
    further had has have having he her here hers him his how i if in into is it its just
    me more most my no nor not now of off on once only or other our ours out over own same
    she should so some such than that the their theirs them then there these they this
    those through to too under until up us very was we were what when where which while
    who whom why will with would you your yours
    get got many much
    d ll m re s t ve aren couldn didn doesn don hadn hasn haven isn shouldn wasn weren wouldn
"""
STOP_WORDS: frozenset[str] = frozenset(_STOP_WORD_TEXT.split())


@dataclass(frozen=True, slots=True)
class SparseVector:
    indices: list[int]
    values: list[float]

    def is_empty(self) -> bool:
        return not self.indices


def stem(token: str) -> str:
    """Fold common English endings. Short tokens and anything with a digit pass through."""
    if len(token) <= 3 or any(char.isdigit() for char in token):
        return token

    if token.endswith(("ies", "ied")) and len(token) > 4:
        token = token[:-3] + "y"
    elif token.endswith(("sses", "ches", "shes", "xes", "zes")):
        token = token[:-2]
    elif token.endswith("s") and not token.endswith(("ss", "us", "is")):
        token = token[:-1]

    for suffix, min_stem in (("ing", 3), ("ed", 3), ("ly", 4), ("ation", 5), ("ion", 4)):
        if token.endswith(suffix) and len(token) - len(suffix) >= min_stem:
            token = token[: -len(suffix)]
            break

    if len(token) > 2 and token[-1] == token[-2] and token[-1] not in _VOWELS:
        token = token[:-1]
    if token.endswith("e") and len(token) > 4:
        token = token[:-1]
    if token.endswith("y") and len(token) > 3 and token[-2] not in _VOWELS:
        token = token[:-1] + "i"
    return token


def raw_tokens(text: str) -> list[str]:
    """Lower-cased tokens before stop word removal and stemming."""
    return _TOKEN.findall(text.lower())


def tokenize(text: str) -> list[str]:
    """Stemmed content terms, in order, with stop words removed."""
    return [stem(token) for token in raw_tokens(text) if token not in STOP_WORDS]


def term_id(term: str) -> int:
    """Stable 32-bit id. Python's built-in hash is salted per process, so it cannot be used."""
    return int.from_bytes(hashlib.blake2b(term.encode("utf-8"), digest_size=4).digest(), "big")


class SparseEncoder:
    """BM25 term weighting without the IDF factor, which Qdrant applies at query time."""

    def __init__(self, k1: float = 1.2, b: float = 0.75) -> None:
        if k1 < 0 or not 0 <= b <= 1:
            raise ValueError("k1 must be non-negative and b must be between 0 and 1")
        self.k1 = k1
        self.b = b

    @property
    def signature(self) -> str:
        """Identifies the encoding for the index fingerprint."""
        return f"bm25-v1:k1={self.k1}:b={self.b}"

    def encode_passages(self, texts: Sequence[str]) -> list[SparseVector]:
        """Encode a corpus. Length normalisation uses the average length of this batch."""
        tokenized = [tokenize(text) for text in texts]
        total = sum(len(tokens) for tokens in tokenized)
        average = total / len(tokenized) if tokenized and total else 1.0
        return [self._encode_passage(tokens, average) for tokens in tokenized]

    def encode_query(self, text: str) -> SparseVector:
        ids = sorted({term_id(term) for term in tokenize(text)})
        return SparseVector(indices=ids, values=[1.0] * len(ids))

    def _encode_passage(self, tokens: Sequence[str], average_length: float) -> SparseVector:
        norm = self.k1 * (1 - self.b + self.b * len(tokens) / average_length)
        weights: dict[int, float] = {}
        for term, frequency in Counter(tokens).items():
            weight = frequency * (self.k1 + 1) / (frequency + norm)
            index = term_id(term)
            weights[index] = weights.get(index, 0.0) + weight
        ordered = sorted(weights.items())
        return SparseVector(
            indices=[index for index, _ in ordered], values=[value for _, value in ordered]
        )
