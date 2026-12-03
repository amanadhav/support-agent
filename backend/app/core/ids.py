"""Prefixed, URL-safe identifiers: sess_, turn_, msg_, call_, act_, span_."""

from __future__ import annotations

from uuid import uuid4


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:16]}"
