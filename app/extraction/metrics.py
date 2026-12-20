"""Lightweight real-time extraction performance, ETA, and error classification."""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional


def classify_error(stage: str, error_message: str) -> str:
    """Categorize an error into standard operational buckets."""
    s = (stage or "").upper()
    msg = (error_message or "").lower()
    if s == "PHOTO":
        return "PHOTO"
    if "auth" in msg or "login" in msg or "credential" in msg or "session expired" in msg:
        return "AUTH"
    if "sqlite" in msg or "database" in msg or "integrity" in msg:
        return "DATABASE"
    if "net::err_" in msg or "timed out" in msg or "timeout" in msg or "connection" in msg:
        return "NETWORK"
    if "http " in msg or "status 4" in msg or "status 5" in msg:
        return "PORTAL_RESPONSE"
    if "pagination" in msg or "next" in s:
        return "PAGINATION"
    if "validation" in msg or "parse" in msg or "missing required" in msg:
        return "PARSING"
    return s or "OTHER"


@dataclass
class StageTimings:
    login_seconds: float = 0.0
    navigation_seconds: float = 0.0
    filter_seconds: float = 0.0
    pagination_seconds: float = 0.0
    detail_fetch_seconds: float = 0.0
    db_write_seconds: float = 0.0
    photo_drain_seconds: float = 0.0


@dataclass
class JobTelemetry:
    """In-memory live telemetry snapshot emitted to the GUI without extra DB writes."""

    job_id: str
    # Progress accounting
    records_fetched: int = 0
    records_parsed: int = 0
    records_committed: int = 0
    duplicates_skipped: int = 0
    records_failed: int = 0
    records_retrying: int = 0
    # Speed & ETA
    current_rpm: float = 0.0
    avg_rpm: float = 0.0
    elapsed_seconds: float = 0.0
    eta_seconds: Optional[float] = None
    eta_display: str = "Calculating ETA..."
    eta_completion_time: str = "—"
    eta_confidence: str = "Warming up"
    ward_progress_pct: float = 0.0
    # Concurrency & requests
    current_concurrency: int = 5
    min_concurrency: int = 2
    max_concurrency: int = 15
    max_concurrency_reached: int = 5
    avg_detail_ms: float = 0.0
    requests_ok: int = 0
    requests_failed: int = 0
    requests_retried: int = 0
    # Photo pipeline
    photos_discovered: int = 0
    photos_processed: int = 0
    photos_pending: int = 0
    photos_failed: int = 0
    photo_completion_pct: float = 0.0
    # Database status
    db_batch_size: int = 100
    db_last_batch_status: str = "Idle"
    db_write_errors: int = 0
    last_checkpoint: str = "—"
    db_persistence_status: str = "WAL Active"


class PerformanceMonitor:
    """Tracks rolling throughput, stage timings, and adaptive ETA."""

    def __init__(self, job_id: str, db_batch_size: int = 100) -> None:
        self.job_id = job_id
        self.db_batch_size = db_batch_size
        self.timings = StageTimings()
        self._extraction_start: Optional[float] = None
        self._window: deque[tuple[float, int]] = deque(maxlen=8)
        self._pages_observed = 0
        self.ward_total_records: Optional[int] = None
        self.ward_records_processed: int = 0
        self.total_wards_in_lga: int = 0
        self.current_ward_index: int = 0
        self._completed_ward_counts: list[int] = []

    def mark_extraction_loop_start(self) -> None:
        now = time.monotonic()
        self._extraction_start = now
        self._window.append((now, 0))

    def start_new_ward(self, ward_idx: int, total_wards: int) -> None:
        if self.ward_records_processed > 0:
            self._completed_ward_counts.append(self.ward_records_processed)
        self.current_ward_index = ward_idx
        self.total_wards_in_lga = total_wards
        self.ward_records_processed = 0
        self.ward_total_records = None

    def record_page_processed(self, records_count: int) -> None:
        self._pages_observed += 1
        self.ward_records_processed += records_count
        self._window.append((time.monotonic(), records_count))

    def compute_speeds(self) -> tuple[float, float, float]:
        """Return (current_rpm, avg_rpm, elapsed_seconds)."""
        if self._extraction_start is None:
            return 0.0, 0.0, 0.0
        now = time.monotonic()
        elapsed = max(0.001, now - self._extraction_start)
        total_rec = sum(c for _, c in self._window)
        avg_rpm = (sum(self._completed_ward_counts) + self.ward_records_processed) / elapsed * 60.0

        if len(self._window) >= 2:
            dt = max(0.5, now - self._window[0][0])
            current_rpm = (total_rec / dt) * 60.0
        else:
            current_rpm = avg_rpm
        return round(current_rpm, 1), round(avg_rpm, 1), elapsed

    def compute_eta(
        self,
        current_rpm: float,
        avg_rpm: float,
        elapsed: float,
        sample_limit: Optional[int] = None,
        total_saved: int = 0,
    ) -> tuple[Optional[float], str, str, str]:
        """Return (eta_seconds, eta_display, completion_time_str, confidence)."""
        effective_rpm = current_rpm if current_rpm > 0 else avg_rpm
        if self._pages_observed < 2 or elapsed < 15.0 or effective_rpm <= 1.0:
            return None, "Calculating ETA...", "—", "Warming up"

        remaining_records: Optional[int] = None
        confidence = "Medium"

        if sample_limit and sample_limit > 0:
            remaining_records = max(0, sample_limit - total_saved)
            confidence = "High"
        elif self.ward_total_records is not None:
            rem_in_ward = max(0, self.ward_total_records - self.ward_records_processed)
            rem_wards = max(0, self.total_wards_in_lga - self.current_ward_index)
            if rem_wards == 0:
                remaining_records = rem_in_ward
                confidence = "High"
            elif self._completed_ward_counts:
                avg_ward_size = sum(self._completed_ward_counts) / len(self._completed_ward_counts)
                remaining_records = int(rem_in_ward + rem_wards * avg_ward_size)
                confidence = "Medium"
            else:
                remaining_records = int(rem_in_ward + rem_wards * max(self.ward_total_records, 500))
                confidence = "Low (1st Ward)"

        if remaining_records is None:
            return None, "Calculating ETA...", "—", "Insufficient ward total"

        eta_sec = (remaining_records / effective_rpm) * 60.0
        eta_int = max(0, int(eta_sec))
        h, rem = divmod(eta_int, 3600)
        m, s = divmod(rem, 60)
        eta_display = f"{h:02d}:{m:02d}:{s:02d}"
        comp_dt = datetime.now() + timedelta(seconds=eta_int)
        return eta_sec, eta_display, comp_dt.strftime("%H:%M:%S"), confidence
