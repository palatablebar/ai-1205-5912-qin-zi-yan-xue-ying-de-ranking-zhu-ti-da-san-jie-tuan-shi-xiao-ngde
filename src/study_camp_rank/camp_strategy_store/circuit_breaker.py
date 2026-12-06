"""Consecutive-anomaly circuit breaker gate for conservative fallback switching."""

from __future__ import annotations

import threading
from dataclasses import dataclass


@dataclass(frozen=True)
class CircuitBreakerPolicy:
    """Confirmation policy balancing fast fallback against false trips."""

    confirm_consecutive_sessions: int = 2

    def normalized_threshold(self) -> int:
        """Never confirm on a single anomalous session."""
        return max(2, int(self.confirm_consecutive_sessions))


class ConsecutiveAnomalyCircuitBreaker:
    """Counts consecutive anomalous sessions before authorizing a fallback switch.

    A single bad session must not flip every later healthy session onto the
    conservative strategy, yet a sustained anomaly burst should switch quickly.
    Healthy sessions reset the streak so isolated blips stay contained.
    """

    def __init__(self, policy: CircuitBreakerPolicy | None = None) -> None:
        self._policy = policy or CircuitBreakerPolicy()
        self._lock = threading.Lock()
        self._consecutive_anomalies = 0

    @property
    def policy(self) -> CircuitBreakerPolicy:
        return self._policy

    @property
    def consecutive_anomalies(self) -> int:
        with self._lock:
            return self._consecutive_anomalies

    def observe(self, anomalous: bool) -> bool:
        """Record one session outcome and return whether fallback is confirmed."""
        with self._lock:
            if anomalous:
                self._consecutive_anomalies += 1
            else:
                self._consecutive_anomalies = 0
            return self._consecutive_anomalies >= self._policy.normalized_threshold()

    def reset(self) -> None:
        """Clear the anomaly streak, e.g. after an operator strategy action."""
        with self._lock:
            self._consecutive_anomalies = 0
