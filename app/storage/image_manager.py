"""Member photograph management with Member ID association, aspect-ratio resizing, and deduplication."""

from __future__ import annotations

import io
import logging
import os
import re
from pathlib import Path
from typing import Optional

from PIL import Image

logger = logging.getLogger("apc_system.images")


def sanitize_filename(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip())


class ImageManager:
    """Stores, resizes (preserving aspect ratio), and validates member photographs keyed by Member ID."""

    def __init__(
        self,
        photos_dir: Path,
        max_dimension: int = 320,
        jpeg_quality: int = 80,
    ) -> None:
        self.photos_dir = photos_dir
        self.max_dimension = max(64, max_dimension)
        self.jpeg_quality = max(30, min(95, jpeg_quality))
        self.photos_dir.mkdir(parents=True, exist_ok=True)

    def target_photo_paths(self, member_id: str, job_root_dir: Path) -> tuple[str, str]:
        """Return deterministic (filename, relative_path) for a Member ID."""
        safe_id = sanitize_filename(member_id)
        target = self.photos_dir / f"{safe_id}.jpg"
        rel = str(target.relative_to(job_root_dir)).replace("\\", "/")
        return target.name, rel

    def get_existing_photo(self, member_id: str) -> Optional[Path]:
        safe_id = sanitize_filename(member_id)
        for ext in (".jpg", ".jpeg", ".png", ".webp"):
            candidate = self.photos_dir / f"{safe_id}{ext}"
            if candidate.exists() and candidate.stat().st_size > 0:
                return candidate
        return None

    def save_photo_bytes(
        self,
        member_id: str,
        image_bytes: bytes,
        job_root_dir: Path,
    ) -> tuple[str, str]:
        """Validate, resize (preserving aspect ratio), and atomically store JPEG for a Member ID.

        Returns (filename, relative_path_from_job_root).
        """
        existing = self.get_existing_photo(member_id)
        if existing is not None:
            rel = str(existing.relative_to(job_root_dir)).replace("\\", "/")
            return existing.name, rel

        safe_id = sanitize_filename(member_id)
        target = self.photos_dir / f"{safe_id}.jpg"
        tmp_target = self.photos_dir / f".{safe_id}.tmp.jpg"

        try:
            with Image.open(io.BytesIO(image_bytes)) as img:
                if max(img.size) > self.max_dimension:
                    img.thumbnail(
                        (self.max_dimension, self.max_dimension),
                        Image.Resampling.LANCZOS,
                    )
                rgb = img.convert("RGB")
                rgb.save(
                    tmp_target,
                    format="JPEG",
                    quality=self.jpeg_quality,
                    optimize=True,
                )
            os.replace(tmp_target, target)
        except Exception as exc:
            if tmp_target.exists():
                try:
                    tmp_target.unlink()
                except OSError:
                    pass
            logger.warning("Invalid/corrupt image for %s: %s", member_id, exc)
            return "", ""

        rel = str(target.relative_to(job_root_dir)).replace("\\", "/")
        return target.name, rel
