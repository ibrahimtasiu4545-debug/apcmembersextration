"""PySide6 QObject worker for running extraction jobs off the main GUI thread."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, QThread, Signal

from app.extraction.engine import ExtractionEngine
from app.models.job import ExtractionJob
from app.storage.database import DatabaseManager


class ExtractionWorker(QObject):
    """Background worker emitting Qt signals for live UI updates."""

    progress_updated = Signal(object)  # ExtractionJob
    telemetry_updated = Signal(object)  # JobTelemetry
    log_received = Signal(str)
    finished = Signal(object)  # ExtractionJob
    error_occurred = Signal(str)

    def __init__(
        self,
        db: DatabaseManager,
        exports_root: Path,
        session_state_path: Optional[Path],
        job: ExtractionJob,
        username: str,
        password: str,
    ) -> None:
        super().__init__()
        self.engine = ExtractionEngine(db, exports_root, session_state_path)
        self.job = job
        self.username = username
        self.password = password

    def run(self) -> None:
        try:
            result = self.engine.run_job(
                job=self.job,
                username=self.username,
                password=self.password,
                on_progress=lambda j: self.progress_updated.emit(j),
                on_log=lambda msg: self.log_received.emit(msg),
                on_telemetry=lambda t: self.telemetry_updated.emit(t),
            )
            self.finished.emit(result)
        except Exception as exc:
            self.error_occurred.emit(str(exc))

    def request_pause(self) -> None:
        self.engine.request_pause()

    def request_cancel(self) -> None:
        self.engine.request_cancel()


def start_worker_thread(worker: ExtractionWorker) -> QThread:
    """Move worker to a QThread and start execution."""
    thread = QThread()
    worker.moveToThread(thread)
    thread.started.connect(worker.run)
    worker.finished.connect(thread.quit)
    worker.error_occurred.connect(thread.quit)
    thread.start()
    return thread
