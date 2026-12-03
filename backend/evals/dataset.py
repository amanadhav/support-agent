"""The golden query set: schema and loader.

`golden.jsonl` has one query per line.

* In-scope queries name the passages that answer them in `expected`. Each entry is a
  document id, optionally narrowed to one section. Every listed passage is an acceptable
  answer source, so a hit on any of them counts.
* Multi-hop queries need two different facts. The passages for the second fact are listed
  in `second_hop`, and coverage means that both facts were retrieved.
* Out-of-scope queries have no expected passage. The right outcome for them is a
  confidence band below `high`.
* `tier` runs the query with that customer tier, as the agent does once the customer is
  known.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.contracts.domain import Tier

GOLDEN_PATH = Path(__file__).resolve().parent / "golden.jsonl"

IN_SCOPE_CATEGORIES: frozenset[str] = frozenset(
    {"direct", "paraphrase", "tier", "multi_hop", "keyword", "adversarial"}
)
OUT_OF_SCOPE_CATEGORIES: frozenset[str] = frozenset(
    {"weather_general", "coding", "competitor", "medical_legal", "prompt_injection", "near_domain"}
)


class PassageRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    doc_id: str = Field(min_length=1)
    section: str | None = None  # None accepts any section of the document

    def matches(self, doc_id: str, section: str) -> bool:
        return self.doc_id == doc_id and (self.section is None or self.section == section)


class GoldenQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1)
    query: str = Field(min_length=1)
    kind: Literal["in_scope", "out_of_scope"]
    category: str
    tier: Tier | None = None
    expected: tuple[PassageRef, ...] = ()
    second_hop: tuple[PassageRef, ...] = ()

    @model_validator(mode="after")
    def _check_shape(self) -> Self:
        if self.kind == "in_scope":
            if self.category not in IN_SCOPE_CATEGORIES:
                raise ValueError(f"{self.id}: unknown in-scope category {self.category!r}")
            if not self.expected:
                raise ValueError(
                    f"{self.id}: an in-scope query needs at least one expected passage"
                )
            if bool(self.second_hop) != (self.category == "multi_hop"):
                raise ValueError(f"{self.id}: second_hop is required for multi_hop and only there")
        else:
            if self.category not in OUT_OF_SCOPE_CATEGORIES:
                raise ValueError(f"{self.id}: unknown out-of-scope category {self.category!r}")
            if self.expected or self.second_hop or self.tier is not None:
                raise ValueError(f"{self.id}: an out-of-scope query has no passages and no tier")
        return self

    @property
    def in_scope(self) -> bool:
        return self.kind == "in_scope"

    @property
    def relevant(self) -> tuple[PassageRef, ...]:
        """Every passage that counts as a hit for ranking metrics."""
        return self.expected + self.second_hop


def load_golden(path: Path = GOLDEN_PATH) -> list[GoldenQuery]:
    queries = [
        GoldenQuery.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    seen: set[str] = set()
    for query in queries:
        if query.id in seen:
            raise ValueError(f"duplicate golden query id {query.id!r}")
        seen.add(query.id)
    return queries
