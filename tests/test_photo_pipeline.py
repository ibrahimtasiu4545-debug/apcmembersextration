"""Tests for ImageManager aspect-ratio resizing and PhotoPipeline background queue."""

import io
from pathlib import Path

from PIL import Image

from app.storage.image_manager import ImageManager
from app.storage.photo_pipeline import PhotoPipeline


def _make_rect_jpeg(width: int, height: int) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), color=(15, 110, 70))
    img.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def test_aspect_ratio_preserving_resize(tmp_path: Path) -> None:
    photos_dir = tmp_path / "Photos"
    mgr = ImageManager(photos_dir, max_dimension=320, jpeg_quality=80)
    raw = _make_rect_jpeg(800, 600)
    fname, rel = mgr.save_photo_bytes("APC-RESIZE-1", raw, tmp_path)
    assert fname == "APC-RESIZE-1.jpg"
    assert rel == "Photos/APC-RESIZE-1.jpg"

    with Image.open(photos_dir / fname) as saved:
        assert saved.size == (320, 240)  # Exact 4:3 aspect ratio preserved


def test_corrupt_image_handled_gracefully(tmp_path: Path) -> None:
    mgr = ImageManager(tmp_path / "Photos")
    fname, rel = mgr.save_photo_bytes("APC-BAD", b"not-an-image", tmp_path)
    assert fname == ""
    assert rel == ""


def test_photo_pipeline_processes_batch_and_drains(tmp_path: Path) -> None:
    photos_dir = tmp_path / "Photos"
    mgr = ImageManager(photos_dir, max_dimension=320, jpeg_quality=80)
    pipeline = PhotoPipeline(mgr, max_workers=3, max_queue_size=50)
    pipeline.start()

    raw = _make_rect_jpeg(640, 640)
    for i in range(15):
        fname, rel = pipeline.enqueue(f"APC-P-{i}", raw, tmp_path)
        assert fname == f"APC-P-{i}.jpg"
        assert rel == f"Photos/APC-P-{i}.jpg"

    pipeline.shutdown(wait=True)
    assert pipeline.processed_count == 15
    assert pipeline.failed_count == 0
    for i in range(15):
        assert (photos_dir / f"APC-P-{i}.jpg").exists()
