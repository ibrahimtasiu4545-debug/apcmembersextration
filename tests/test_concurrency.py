"""Tests for AdaptiveConcurrencyController and PhotoPipeline failure tracking."""

from pathlib import Path

from app.extraction.concurrency import AdaptiveConcurrencyController
from app.storage.image_manager import ImageManager
from app.storage.photo_pipeline import PhotoPipeline


def test_concurrency_scales_up_and_down() -> None:
    ctrl = AdaptiveConcurrencyController(initial=5, minimum=2, maximum=15, fast_threshold_ms=450.0, slow_threshold_ms=1500.0)
    assert ctrl.current == 5

    # 3 fast clean batches -> scale up to 7
    for _ in range(3):
        ctrl.record_batch(batch_size=5, elapsed_ms=800.0, successes=5, failures=0)
    assert ctrl.current == 7
    assert ctrl.max_reached == 7

    # Error batch -> scale down
    ctrl.record_batch(batch_size=7, elapsed_ms=1000.0, successes=6, failures=1)
    assert ctrl.current < 7
    assert ctrl.current >= 2

    # Sustained slow batches -> EMA crosses slow_threshold_ms and scales down to minimum
    for _ in range(4):
        ctrl.record_batch(batch_size=3, elapsed_ms=9000.0, successes=3, failures=0)
    assert ctrl.current == 2


def test_photo_pipeline_records_failed_tasks(tmp_path: Path) -> None:
    mgr = ImageManager(tmp_path / "Photos")
    pipeline = PhotoPipeline(mgr, max_workers=2, max_queue_size=10)
    pipeline.start()
    pipeline.enqueue("APC-BAD-1", b"corrupt-bytes", tmp_path)
    pipeline.shutdown(wait=True)

    failed = pipeline.pop_failed_tasks()
    assert len(failed) == 1
    assert failed[0][0] == "APC-BAD-1"
