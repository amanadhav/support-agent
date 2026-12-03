"""Fixtures for the tool layer tests. The doubles they hand out live in support.py."""

from __future__ import annotations

import pytest

from app.tools.crm import MockCrm

from .support import FakeClock, Harness, make_harness


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def h(clock: FakeClock) -> Harness:
    return make_harness(clock)


@pytest.fixture
def crm(h: Harness) -> MockCrm:
    return h.crm
