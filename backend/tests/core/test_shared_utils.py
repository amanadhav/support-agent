from __future__ import annotations

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from app.contracts.events import Heartbeat
from app.core.events import EventStamper
from app.core.ids import new_id
from app.core.redact import REDACTED, mask_email, redact_payload, redact_text
from app.core.settings_base import ModuleSettings


class DemoSettings(ModuleSettings):
    model_config = SettingsConfigDict(env_prefix="DEMO_")

    top_k: int = 5
    vendor_key: str | None = Field(default=None, validation_alias="DEMO_VENDOR_KEY_RAW")


def test_module_settings_use_prefix_alias_and_ignore_unknown(monkeypatch) -> None:
    monkeypatch.setenv("DEMO_TOP_K", "9")
    monkeypatch.setenv("DEMO_VENDOR_KEY_RAW", "abc")
    monkeypatch.setenv("DEMO_SOMETHING_ELSE", "ignored")
    settings = DemoSettings()
    assert settings.top_k == 9
    assert settings.vendor_key == "abc"


def test_ids_are_prefixed_and_unique() -> None:
    first, second = new_id("turn"), new_id("turn")
    assert first.startswith("turn_") and first != second


def test_stamper_assigns_increasing_seq_and_timestamps() -> None:
    stamper = EventStamper()
    a, b = stamper.stamp(Heartbeat()), stamper.stamp(Heartbeat())
    assert (a.seq, b.seq) == (1, 2)
    assert 0 < a.ts <= b.ts


def test_redaction_masks_emails_secrets_and_card_numbers() -> None:
    assert mask_email("bob@startup.example") == "b***@startup.example"
    assert redact_text("card 4242424242424242 for bob@startup.example") == (
        f"card {REDACTED} for b***@startup.example"
    )
    payload = {"email": "alice@acme.example", "pin_last2": "42", "nested": [{"token": "t"}]}
    assert redact_payload(payload) == {
        "email": "a***@acme.example",
        "pin_last2": REDACTED,
        "nested": [{"token": REDACTED}],
    }
    assert payload["pin_last2"] == "42"
