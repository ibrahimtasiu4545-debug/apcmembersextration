"""Adaptive concurrency controller for portal detail-page fetching."""

from __future__ import annotations

import logging
from dataclasses import dataclass

logger = logging.getLogger("apc_system.concurrency")


@dataclass
class ConcurrencyMetrics:
    current_concurrency: int
    max_concurrency_reached: int
    total_requests: int = 0
    successful_requests: int = 0
    failed_requests: int = 0
    timeout_requests: int = 0
    retry_count: int = 0
    avg_item_ms: float = 0.0


class AdaptiveConcurrencyController:
    """Adjusts detail-fetch concurrency dynamically based on measured portal latency and errors."""

    def __init__(
        self,
        initial: int = 5,
        minimum: int = 2,
        maximum: int = 15,
        fast_threshold_ms: float = 450.0,
        slow_threshold_ms: float = 1500.0,
    ) -> None:
        self.minimum = max(1, minimum)
        self.maximum = max(self.minimum, maximum)
        self.current = max(self.minimum, min(self.maximum, initial))
        self.max_reached = self.current
        self.fast_threshold_ms = fast_threshold_ms
        self.slow_threshold_ms = slow_threshold_ms

        self._clean_streak = 0
        self.total_requests = 0
        self.successful_requests = 0
        self.failed_requests = 0
        self.timeout_requests = 0
        self.retry_count = 0
        self.avg_item_ms = 0.0

    def record_batch(
        self,
        batch_size: int,
        elapsed_ms: float,
        successes: int,
        failures: int,
        timeouts: int = 0,
        retries: int = 0,
    ) -> int:
        """Record batch outcome and adjust concurrency. Returns the new concurrency level."""
        self.total_requests += batch_size
        self.successful_requests += successes
        self.failed_requests += failures
        self.timeout_requests += timeouts
        self.retry_count += retries

        per_item_ms = elapsed_ms / max(1, batch_size)
        if self.avg_item_ms == 0.0:
            self.avg_item_ms = per_item_ms
        else:
            self.avg_item_ms = (0.7 * self.avg_item_ms) + (0.3 * per_item_ms)

        prev = self.current
        if failures > 0 or timeouts > 0:
            self._clean_streak = 0
            new_val = max(self.minimum, self.current // 2 if self.current > 4 else self.current - 1)
            if new_val != self.current:
                self.current = new_val
                logger.info(
                    "Concurrency reduced %d -> %d (failures=%d, timeouts=%d, avg_item_ms=%.1f)",
                    prev,
                    self.current,
                    failures,
                    timeouts,
                    self.avg_item_ms,
                )
        elif self.avg_item_ms > self.slow_threshold_ms:
            self._clean_streak = 0
            new_val = max(self.minimum, self.current - 2)
            if new_val != self.current:
                self.current = new_val
                logger.info(
                    "Concurrency reduced %d -> %d (portal slow: avg_item_ms=%.1f > %.1f)",
                    prev,
                    self.current,
                    self.avg_item_ms,
                    self.slow_threshold_ms,
                )
        else:
            self._clean_streak += 1
            if self._clean_streak >= 3 and self.avg_item_ms <= self.fast_threshold_ms:
                self._clean_streak = 0
                new_val = min(self.maximum, self.current + 2)
                if new_val != self.current:
                    self.current = new_val
                    self.max_reached = max(self.max_reached, self.current)
                    logger.info(
                        "Concurrency increased %d -> %d (3 clean batches, avg_item_ms=%.1f)",
                        prev,
                        self.current,
                        self.avg_item_ms,
                    )

        return self.current

    def snapshot(self) -> ConcurrencyMetrics:
        return ConcurrencyMetrics(
            current_concurrency=self.current,
            max_concurrency_reached=self.max_reached,
            total_requests=self.total_requests,
            successful_requests=self.successful_requests,
            failed_requests=self.failed_requests,
            timeout_requests=self.timeout_requests,
            retry_count=self.retry_count,
            avg_item_ms=round(self.avg_item_ms, 1),
        )
