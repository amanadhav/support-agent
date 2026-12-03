from __future__ import annotations

from app.llm.breaker import CircuitBreaker

from .fakes import FakeClock


def breaker(clock: FakeClock, *, threshold: int = 3, cooldown_ms: float = 1_000) -> CircuitBreaker:
    return CircuitBreaker(failure_threshold=threshold, cooldown_ms=cooldown_ms, clock=clock)


def test_opens_only_after_the_threshold_of_consecutive_failures() -> None:
    clock = FakeClock()
    cb = breaker(clock)

    cb.record_failure()
    cb.record_failure()
    assert cb.state == "closed" and cb.allow()

    cb.record_failure()
    assert cb.state == "open" and not cb.allow()


def test_a_success_resets_the_failure_count() -> None:
    clock = FakeClock()
    cb = breaker(clock)

    cb.record_failure()
    cb.record_failure()
    cb.record_success()
    cb.record_failure()
    cb.record_failure()

    assert cb.state == "closed"


def test_stays_open_until_the_cooldown_has_passed() -> None:
    clock = FakeClock()
    cb = breaker(clock, threshold=1)
    cb.record_failure()

    clock.advance(999)
    assert cb.state == "open" and not cb.allow()

    clock.advance(1)
    assert cb.state == "half_open"


def test_half_open_admits_exactly_one_probe() -> None:
    clock = FakeClock()
    cb = breaker(clock, threshold=1)
    cb.record_failure()
    clock.advance(1_000)

    assert cb.allow() is True
    assert cb.allow() is False  # a second caller must not pile onto a recovering target


def test_successful_probe_closes_the_circuit() -> None:
    clock = FakeClock()
    cb = breaker(clock, threshold=1)
    cb.record_failure()
    clock.advance(1_000)
    cb.allow()

    cb.record_success()

    assert cb.state == "closed"
    assert cb.allow() and cb.allow()


def test_failed_probe_opens_the_circuit_for_another_full_cooldown() -> None:
    clock = FakeClock()
    cb = breaker(clock, threshold=1)
    cb.record_failure()
    clock.advance(1_000)
    cb.allow()

    cb.record_failure()

    assert cb.state == "open"
    clock.advance(999)
    assert not cb.allow()
    clock.advance(1)
    assert cb.allow()


def test_release_frees_the_probe_slot_without_a_verdict() -> None:
    clock = FakeClock()
    cb = breaker(clock, threshold=1)
    cb.record_failure()
    clock.advance(1_000)
    cb.allow()

    cb.release()

    assert cb.state == "half_open"
    assert cb.allow() is True


def test_zero_cooldown_goes_straight_to_half_open() -> None:
    clock = FakeClock()
    cb = breaker(clock, threshold=1, cooldown_ms=0)

    cb.record_failure()

    assert cb.state == "half_open"
