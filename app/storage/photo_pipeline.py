"""Non-blocking background photograph processing pipeline with bounded backpressure queue."""

from __future__ import annotations

import logging
import queue
import threading
from pathlib import Path
from typing import Optional

from app.storage.image_manager import ImageManager

logger = logging.getLogger("apc_system.photo_pipeline")

_SENTINEL = None


class PhotoPipeline:
    """Processes and resizes member photographs asynchronously in worker threads."""

    def __init__(
        self,
        image_manager: ImageManager,
        max_workers: int = 3,
        max_queue_size: int = 300,
    ) -> None:
        self.image_manager = image_manager
        self.max_workers = max(1, max_workers)
        self._queue: queue.Queue[Optional[tuple[str, bytes, Path]]] = queue.Queue(
            maxsize=max_queue_size
        )
        self._lock = threading.Lock()
        self.enqueued_count = 0
        self.processed_count = 0
        self.failed_count = 0
        self._failed_tasks: list[tuple[str, str]] = []
        self._threads: list[threading.Thread] = []
        self._started = False

    @property
    def pending_count(self) -> int:
        return self._queue.qsize()

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        for idx in range(self.max_workers):
            t = threading.Thread(
                target=self._worker_loop,
                name=f"PhotoWorker-{idx + 1}",
                daemon=True,
            )
            t.start()
            self._threads.append(t)

    def enqueue(
        self,
        member_id: str,
        image_bytes: bytes,
        job_root_dir: Path,
    ) -> tuple[str, str]:
        """Queue photo bytes for background resize/save and return deterministic (filename, rel_path)."""
        if not self._started:
            self.start()

        existing = self.image_manager.get_existing_photo(member_id)
        if existing is not None:
            rel = str(existing.relative_to(job_root_dir)).replace("\\", "/")
            return existing.name, rel

        fname, rel = self.image_manager.target_photo_paths(member_id, job_root_dir)
        self._queue.put((member_id, image_bytes, job_root_dir))
        with self._lock:
            self.enqueued_count += 1
        return fname, rel

    def _worker_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is _SENTINEL:
                self._queue.task_done()
                break
            member_id, image_bytes, job_root_dir = item
            try:
                fname, _ = self.image_manager.save_photo_bytes(
                    member_id, image_bytes, job_root_dir
                )
                with self._lock:
                    if fname:
                        self.processed_count += 1
                    else:
                        self.failed_count += 1
                        self._failed_tasks.append((member_id, "Invalid or corrupt image bytes"))
            except Exception as exc:
                logger.warning("PhotoWorker error for %s: %s", member_id, exc)
                with self._lock:
                    self.failed_count += 1
                    self._failed_tasks.append((member_id, str(exc)))
            finally:
                self._queue.task_done()

    def pop_failed_tasks(self) -> list[tuple[str, str]]:
        """Return and clear any failed photo tasks so the engine can log/persist them."""
        with self._lock:
            items = list(self._failed_tasks)
            self._failed_tasks.clear()
            return items

    def shutdown(self, wait: bool = True) -> None:
        """Drain queued photo tasks and stop worker threads cleanly."""
        if not self._started:
            return
        if wait:
            self._queue.join()
        for _ in self._threads:
            self._queue.put(_SENTINEL)
        for t in self._threads:
            t.join(timeout=10.0)
        self._threads.clear()
        self._started = False
