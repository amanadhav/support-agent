from __future__ import annotations

import os

import pytest
from pydantic import ValidationError

from app.core.app_settings import AppSettings
from app.core.settings_base import BACKEND_DIR


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.upper().startswith("APP_"):
            monkeypatch.delenv(name)


def load(**overrides: object) -> AppSettings:
    return AppSettings(_env_file=None, **overrides)


def test_defaults_match_the_documented_behaviour() -> None:
    settings = load()

    assert settings.env == "dev"
    assert settings.log_level == "INFO"
    assert settings.cors_origins == ["http://localhost:3000"]
    assert settings.session_ttl_seconds == 6 * 60 * 60
    assert settings.session_backend == "memory"
    assert settings.sessions_db_path == BACKEND_DIR / "data" / "sessions.db"
    assert settings.chaos_enabled is True
    assert settings.heartbeat_seconds == 15.0
    assert settings.runner == "fixture"
    assert settings.fixture_speed == 1.0
    assert settings.version


def test_values_come_from_app_prefixed_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("APP_SESSION_BACKEND", "sqlite")
    monkeypatch.setenv("APP_SESSIONS_DB_PATH", "var/sessions.db")
    monkeypatch.setenv("APP_SESSION_TTL_SECONDS", "90")
    monkeypatch.setenv("APP_CHAOS_ENABLED", "false")
    monkeypatch.setenv("APP_FIXTURE_SPEED", "0")
    monkeypatch.setenv("APP_TRACE_RETENTION_PER_SESSION", "7")

    settings = load()

    assert settings.env == "prod"
    assert settings.session_backend == "sqlite"
    assert settings.sessions_db_path.as_posix() == "var/sessions.db"
    assert settings.session_ttl_seconds == 90
    assert settings.chaos_enabled is False
    assert settings.fixture_speed == 0.0
    assert settings.trace_retention_per_session == 7


def test_cors_origins_are_a_comma_separated_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_CORS_ORIGINS", " https://a.example , https://b.example,, ")

    assert load().cors_origins == ["https://a.example", "https://b.example"]


def test_cors_origins_accept_a_list_when_set_in_code() -> None:
    assert load(cors_origins=["https://a.example"]).cors_origins == ["https://a.example"]


def test_log_level_is_normalised_and_validated() -> None:
    assert load(log_level=" debug ").log_level == "DEBUG"
    with pytest.raises(ValidationError, match="unknown log level"):
        load(log_level="chatty")


@pytest.mark.parametrize(
    "overrides",
    [
        {"session_ttl_seconds": 0},
        {"heartbeat_seconds": 0},
        {"fixture_speed": -1},
        {"trace_retention_per_session": 0},
        {"runner": "llm"},
        {"session_backend": "redis"},
        {"env": "staging"},
    ],
)
def test_out_of_range_values_are_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        load(**overrides)
