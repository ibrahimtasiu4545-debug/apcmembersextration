"""PySide6 QObject worker for running extraction jobs off the main GUI thread."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, QThread, Signal

from app.browser.playwright_service import PlaywrightService
from app.browser.portal_client import PortalClient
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


class ReconcileResolveWorker(QObject):
    """Background worker for verifying LGA site totals and resolving missing/failed records."""

    progress_changed = Signal(int, str)
    log_received = Signal(str)
    finished = Signal(dict)
    error_occurred = Signal(str)

    def __init__(
        self,
        db: DatabaseManager,
        exports_root: Path,
        session_state_path: Optional[Path],
        lgas: list[str],
        login_url: str,
        portal_url: str,
        state: str,
        username: str,
        password: str,
        resolve_missing: bool = True,
        headless: bool = False,
        capture_photos: bool = True,
    ) -> None:
        super().__init__()
        self.engine = ExtractionEngine(db, exports_root, session_state_path)
        self.lgas = list(lgas)
        self.login_url = login_url
        self.portal_url = portal_url
        self.state = state
        self.username = username
        self.password = password
        self.resolve_missing = resolve_missing
        self.headless = headless
        self.capture_photos = capture_photos

    def run(self) -> None:
        try:
            summary = self.engine.verify_and_resolve_lgas(
                lgas=self.lgas,
                login_url=self.login_url,
                portal_url=self.portal_url,
                state=self.state,
                username=self.username,
                password=self.password,
                resolve_missing=self.resolve_missing,
                headless=self.headless,
                capture_photos=self.capture_photos,
                on_log=lambda m: self.log_received.emit(m),
                on_progress=lambda pct, msg: self.progress_changed.emit(pct, msg),
            )
            self.finished.emit(summary)
        except Exception as exc:
            self.error_occurred.emit(str(exc))

    def request_pause(self) -> None:
        self.engine.request_pause()

    def request_cancel(self) -> None:
        self.engine.request_cancel()


class WardFetchWorker(QObject):
    """Background worker that fetches live wards for selected LGA(s) from the portal."""

    wards_loaded = Signal(dict)  # {lga: [ward1, ward2, ...]}
    error_occurred = Signal(str)

    def __init__(
        self,
        db: DatabaseManager,
        session_state_path: Optional[Path],
        lgas: list[str],
        login_url: str,
        state: str,
        username: str,
        password: str,
        headless: bool = True,
    ) -> None:
        super().__init__()
        self.db = db
        self.session_state_path = session_state_path
        self.lgas = list(lgas)
        self.login_url = login_url
        self.state = state
        self.username = username
        self.password = password
        self.headless = headless

    def run(self) -> None:
        browser = PlaywrightService(
            headless=self.headless,
            storage_state_path=self.session_state_path,
            block_non_essential_assets=True,
        )
        try:
            browser.start()
            client = PortalClient(browser)
            client.login(self.login_url, self.username, self.password)
            client.navigate_to_all_members()
            result: dict[str, list[str]] = {}
            for lga in self.lgas:
                wards = client.get_wards_for_lga(self.state, lga)
                if wards:
                    self.db.save_ward_catalog(lga, wards)
                result[lga] = wards
            self.wards_loaded.emit(result)
        except Exception as exc:
            self.error_occurred.emit(str(exc))
        finally:
            browser.stop()


def start_worker_thread(worker: QObject) -> QThread:
    """Move worker to a QThread and start execution."""
    thread = QThread()
    worker.moveToThread(thread)
    thread.started.connect(worker.run)
    for sig_name in ("finished", "wards_loaded", "error_occurred"):
        sig = getattr(worker, sig_name, None)
        if sig is not None:
            sig.connect(thread.quit)
    thread.start()
    return thread
