"""PII redaction for anything that leaves the server in events, traces, or logs."""

from __future__ import annotations

import re
from typing import Any

REDACTED = "[redacted]"
SENSITIVE_KEYS = frozenset(
    {"pin", "pin_last2", "password", "secret", "token", "api_key", "authorization", "card_number"}
)
_EMAIL = re.compile(r"\b([A-Za-z0-9])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_LONG_DIGITS = re.compile(r"\b\d{12,19}\b")  # card-like numbers


def mask_email(email: str) -> str:
    """bob@startup.example -> b***@startup.example"""
    return _EMAIL.sub(r"\1***@\2", email)


def redact_text(text: str) -> str:
    return _LONG_DIGITS.sub(REDACTED, mask_email(text))


def redact_payload(value: Any) -> Any:
    """Recursively redact a JSON-like structure. Returns a new structure."""
    if isinstance(value, dict):
        return {
            key: REDACTED if str(key).lower() in SENSITIVE_KEYS else redact_payload(item)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [redact_payload(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value
