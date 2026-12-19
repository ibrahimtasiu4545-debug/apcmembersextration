"""Member photograph management with Member ID association and deduplication."""

from __future__ import annotations

import io
import logging
import re
from pathlib import Path
from typing import Optional

from PIL import Image

logger = logging.getLogger("apc_system.images")


def sanitize_filename(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip())


class ImageManager:
    """Stores and validates authorized member photographs keyed by Member ID."""

    def __init__(self, photos_dir: Path) -> None:
        self.photos_dir = photos_dir
        self.photos_dir.mkdir(parents=True, exist_ok=True)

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
        """Validate, normalize, and store image bytes for a Member ID.

        Returns (filename, relative_path_from_job_root).
        """
        existing = self.get_existing_photo(member_id)
        if existing is not None:
            rel = str(existing.relative_to(job_root_dir)).replace("\\", "/")
            return existing.name, rel

        safe_id = sanitize_filename(member_id)
        try:
            with Image.open(io.BytesIO(image_bytes)) as img:
                rgb = img.convert("RGB")
                target = self.photos_dir / f"{safe_id}.jpg"
                rgb.save(target, format="JPEG", quality=90)
        except Exception as exc:
            logger.warning("Could not process image for %s via Pillow: %s", member_id, exc)
            target = self.photos_dir / f"{safe_id}.bin"
            target.write_bytes(image_bytes)

        rel = str(target.relative_to(job_root_dir)).replace("\\", "/")
        return target.name, rel
