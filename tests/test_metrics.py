"""Tests for PerformanceMonitor, ETA calculation, and error categorization."""

import time

from app.extraction.metrics import PerformanceMonitor, classify_error


def test_error_classification() -> None:
    assert classify_error("PHOTO", "Invalid image") == "PHOTO"
    assert classify_error("DETAIL", "net::ERR_INTERNET_DISCONNECTED") == "NETWORK"
    assert classify_error("LOGIN", "Authentication failed") == "AUTH"
    assert classify_error("DETAIL", "HTTP 502 Bad Gateway") == "PORTAL_RESPONSE"
    assert classify_error("DB", "sqlite3.OperationalError: database is locked") == "DATABASE"
    assert classify_error("LISTING", "Missing required Member ID") == "PARSING"
    assert classify_error("PAGINATION", "Next button failed") == "PAGINATION"


def test_eta_warmup_and_calculation() -> None:
    mon = PerformanceMonitor("JOB-M1")
    mon.mark_extraction_loop_start()
    mon.start_new_ward(1, 5)
    mon.ward_total_records = 1000

    # Before 2 pages -> Calculating ETA
    mon.record_page_processed(100)
    cur_rpm, avg_rpm, elapsed = mon.compute_speeds()
    eta_sec, eta_disp, _, conf = mon.compute_eta(cur_rpm, avg_rpm, elapsed)
    assert eta_sec is None
    assert eta_disp == "Calculating ETA..."
    assert conf == "Warming up"

    # Simulate 2nd page after >=15s
    mon._extraction_start = time.monotonic() - 20.0
    mon._window.clear()
    mon._window.append((time.monotonic() - 20.0, 100))
    mon._window.append((time.monotonic(), 100))
    mon._pages_observed = 2
    mon.ward_records_processed = 200

    cur_rpm, avg_rpm, elapsed = mon.compute_speeds()
    assert cur_rpm > 0 and avg_rpm > 0
    eta_sec, eta_disp, comp_time, _ = mon.compute_eta(cur_rpm, avg_rpm, elapsed)
    assert eta_sec is not None and eta_sec > 0
    assert ":" in eta_disp and ":" in comp_time
