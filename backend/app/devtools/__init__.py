"""Development stand-ins that let the platform run before every module exists."""

from .fixture_runner import FIXTURE_DEMO_ACCOUNTS, FixtureRunner, select_scenario

__all__ = ["FIXTURE_DEMO_ACCOUNTS", "FixtureRunner", "select_scenario"]
