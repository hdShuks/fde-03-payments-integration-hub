"""Resilience helpers for calls to external systems: retries with backoff and a circuit breaker."""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


class ConnectorError(Exception):
    """A downstream system failed in a way the caller may retry."""


class CircuitOpenError(ConnectorError):
    pass


class CircuitBreaker:
    def __init__(self, name: str, failure_threshold: int = 5, reset_after_s: float = 30.0):
        self.name, self.failure_threshold, self.reset_after_s = name, failure_threshold, reset_after_s
        self.failures = 0
        self.opened_at: float | None = None

    @property
    def state(self) -> str:
        if self.opened_at is None:
            return "closed"
        return "half_open" if time.monotonic() - self.opened_at >= self.reset_after_s else "open"

    def call(self, fn: Callable[[], T]) -> T:
        if self.state == "open":
            raise CircuitOpenError(f"{self.name} circuit is open")
        try:
            result = fn()
        except ConnectorError:
            self.failures += 1
            if self.failures >= self.failure_threshold or self.state == "half_open":
                self.opened_at = time.monotonic()
            raise
        self.failures, self.opened_at = 0, None
        return result


def with_retry(fn: Callable[[], T], attempts: int = 3, base_delay_s: float = 0.05) -> T:
    last: Exception | None = None
    for i in range(attempts):
        try:
            return fn()
        except CircuitOpenError:
            raise
        except ConnectorError as exc:
            last = exc
            time.sleep(base_delay_s * (2**i))
    assert last is not None
    raise last
