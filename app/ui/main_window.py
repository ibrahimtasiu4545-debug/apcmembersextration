"""Main Application Window with enterprise sidebar navigation and background job orchestration."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QThread, QTimer
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app import __app_name__, __version__
from app.config.constants import JobStatus
from app.config.settings import AppSettings, get_default_data_dir
from app.core.security import CredentialManager
from app.extraction.worker import ExtractionWorker, ReconcileResolveWorker, start_worker_thread
from app.models.job import ExtractionConfig, ExtractionJob
from app.storage.database import DatabaseManager
from app.ui.pages.dashboard_page import DashboardPage
from app.ui.pages.data_matching_page import DataMatchingPage
from app.ui.pages.extracted_records_page import ExtractedRecordsPage
from app.ui.pages.extraction_history_page import ExtractionHistoryPage
from app.ui.pages.extraction_jobs_page import ExtractionJobsPage
from app.ui.pages.extraction_setup_page import ExtractionSetupPage
from app.ui.pages.portal_config_page import PortalConfigPage
from app.ui.pages.reports_exports_page import ReportsExportsPage
from app.ui.pages.settings_page import SettingsPage


class MainWindow(QMainWindow):
    """Main desktop window hosting sidebar navigation and stacked application pages."""

    def __init__(
        self,
        db: DatabaseManager,
        settings: AppSettings,
        cred_mgr: CredentialManager,
        auto_start_preset: Optional[str] = None,
        auto_resume: bool = True,
    ) -> None:
        super().__init__()
        self.db = db
        self.settings = settings
        self.cred_mgr = cred_mgr
        self._worker_thread: Optional[QThread] = None
        self._worker: Optional[ExtractionWorker] = None

        self.setWindowTitle(f"{__app_name__} v{__version__}")
        self.resize(1340, 860)
        self._build_ui()

        if auto_start_preset:
            QTimer.singleShot(500, lambda: self._start_saved_preset(auto_start_preset))
        elif auto_resume and self.settings.auto_resume_unfinished_jobs:
            QTimer.singleShot(600, self._check_and_auto_resume_unfinished_job)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Sidebar
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(240)
        sb_lay = QVBoxLayout(sidebar)
        sb_lay.setContentsMargins(14, 20, 14, 16)
        sb_lay.setSpacing(6)

        sb_title = QLabel("APC Data System")
        sb_title.setObjectName("SidebarTitle")
        sb_sub = QLabel("Katsina Membership Extraction")
        sb_sub.setObjectName("SidebarSubtitle")
        sb_lay.addWidget(sb_title)
        sb_lay.addWidget(sb_sub)
        sb_lay.addSpacing(14)

        self.stack = QStackedWidget()

        self.page_dashboard = DashboardPage(self.db)
        self.page_portal = PortalConfigPage(self.settings, self.cred_mgr)
        self.page_setup = ExtractionSetupPage(self.settings, db=self.db, cred_mgr=self.cred_mgr)
        self.page_jobs = ExtractionJobsPage(self.db)
        self.page_records = ExtractedRecordsPage(self.db)
        self.page_reports = ReportsExportsPage(self.db, self.settings)
        self.page_matching = DataMatchingPage(self.db, self.settings)
        self.page_history = ExtractionHistoryPage(self.db)
        self.page_settings = SettingsPage(self.db, self.settings)

        nav_items = [
            ("Dashboard", self.page_dashboard),
            ("Portal Configuration", self.page_portal),
            ("Extraction Setup", self.page_setup),
            ("Extraction Jobs", self.page_jobs),
            ("Extracted Records", self.page_records),
            ("Download Records", self.page_reports),
            ("Data Matching", self.page_matching),
            ("Extraction History", self.page_history),
            ("Settings", self.page_settings),
        ]

        self._nav_buttons: list[QPushButton] = []
        for idx, (label, page) in enumerate(nav_items):
            self.stack.addWidget(page)
            btn = QPushButton(label)
            btn.setProperty("class", "nav-btn")
            btn.clicked.connect(lambda _=False, i=idx: self._switch_page(i))
            sb_lay.addWidget(btn)
            self._nav_buttons.append(btn)

        sb_lay.addStretch()
        ver_lbl = QLabel(f"Version {__version__}")
        ver_lbl.setObjectName("SidebarSubtitle")
        sb_lay.addWidget(ver_lbl)

        root.addWidget(sidebar)
        root.addWidget(self.stack, 1)

        # Wire cross-page signals
        self.page_dashboard.new_extraction_requested.connect(lambda: self._switch_page(2))
        self.page_dashboard.open_portal_config_requested.connect(lambda: self._switch_page(1))
        self.page_dashboard.verify_site_totals_requested.connect(
            lambda lgas: self._start_reconcile_resolve(lgas, resolve_missing=False)
        )
        self.page_dashboard.resolve_missing_requested.connect(
            lambda lgas: self._start_reconcile_resolve(lgas, resolve_missing=True)
        )
        self.page_setup.start_job_requested.connect(self._start_new_extraction_job)
        self.page_jobs.pause_requested.connect(self._pause_active_job)
        self.page_jobs.cancel_requested.connect(self._cancel_active_job)
        self.page_jobs.resume_requested.connect(self._resume_job)
        self.page_jobs.resolve_errors_requested.connect(
            lambda lgas: self._start_reconcile_resolve(lgas, resolve_missing=True)
        )
        self.page_history.resume_job_requested.connect(self._resume_job)

        self._switch_page(0)

    def _switch_page(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        for i, btn in enumerate(self._nav_buttons):
            btn.setProperty("active", "true" if i == index else "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

        current = self.stack.currentWidget()
        if hasattr(current, "refresh"):
            current.refresh()

    def _get_credentials_or_warn(self) -> Optional[tuple[str, str]]:
        username = self.settings.portal_username.strip()
        if not username:
            QMessageBox.warning(
                self,
                "Portal Credentials Missing",
                "Please configure and save portal login credentials in Portal Configuration first.",
            )
            self._switch_page(1)
            return None
        password = self.cred_mgr.get_password(username)
        if not password:
            QMessageBox.warning(
                self,
                "Password Missing",
                "Saved password could not be retrieved. Please re-enter it in Portal Configuration.",
            )
            self._switch_page(1)
            return None
        return username, password

    def _start_saved_preset(self, preset_name: str) -> None:
        preset_file = get_default_data_dir() / "extraction_presets.json"
        if not preset_file.is_file():
            QMessageBox.warning(
                self, "Preset Not Found", f"Saved presets file not found:\n{preset_file}"
            )
            return
        try:
            presets = json.loads(preset_file.read_text(encoding="utf-8"))
            raw = presets.get(preset_name)
            if not isinstance(raw, dict):
                QMessageBox.warning(
                    self, "Preset Not Found", f"Preset '{preset_name}' was not found."
                )
                return
            cfg = ExtractionConfig.from_dict(raw)
        except Exception as exc:
            QMessageBox.critical(self, "Preset Load Error", f"Could not load '{preset_name}':\n{exc}")
            return
        self._start_new_extraction_job(cfg)

    def _start_new_extraction_job(self, config: ExtractionConfig) -> None:
        if self._worker_thread and self._worker_thread.isRunning():
            QMessageBox.warning(self, "Job Running", "An extraction job is already running.")
            return
        creds = self._get_credentials_or_warn()
        if not creds:
            return

        seq = self.db.next_job_sequence_number()
        job_id = f"Extraction_Job_{seq:03d}"
        job = ExtractionJob(job_id=job_id, config=config, status=JobStatus.PENDING)
        self.db.create_job(job)
        self._launch_worker(job, creds[0], creds[1])

    def _check_and_auto_resume_unfinished_job(self) -> None:
        """Automatically detect and resume the latest unfinished extraction job on app startup."""
        if self._worker_thread and self._worker_thread.isRunning():
            return
        job = self.db.get_latest_unfinished_job()
        if not job:
            return
        username = self.settings.portal_username.strip()
        if not username:
            return
        password = self.cred_mgr.get_password(username)
        if not password:
            return

        self._switch_page(3)
        self.page_jobs.append_log(
            f"Unfinished job detected on launch: {job.job_id} ({job.config.job_name}) "
            f"[previous status: {job.status.value}]. Auto-resuming from last checkpoint..."
        )
        self._launch_worker(job, username, password)

    def _resume_job(self, job_id: str) -> None:
        if self._worker_thread and self._worker_thread.isRunning():
            QMessageBox.warning(self, "Job Running", "An extraction job is already running.")
            return
        creds = self._get_credentials_or_warn()
        if not creds:
            return
        job = self.db.get_job(job_id)
        if not job:
            return
        self._launch_worker(job, creds[0], creds[1])

    def _launch_worker(self, job: ExtractionJob, username: str, password: str) -> None:
        self._switch_page(3)
        self.page_jobs.bind_job(job)
        self.page_jobs.append_log(f"--- Starting {job.job_id}: {job.config.job_name} ---")

        session_path = get_default_data_dir() / "session_state.json"
        self._worker = ExtractionWorker(
            db=self.db,
            exports_root=Path(self.settings.exports_root_dir),
            session_state_path=session_path,
            job=job,
            username=username,
            password=password,
        )
        self._worker.progress_updated.connect(self.page_jobs.bind_job)
        self._worker.telemetry_updated.connect(self.page_jobs.bind_telemetry)
        self._worker.log_received.connect(self.page_jobs.append_log)
        self._worker.finished.connect(self._on_job_finished)
        self._worker.error_occurred.connect(
            lambda err: QMessageBox.critical(self, "Extraction Error", err)
        )
        self._worker_thread = start_worker_thread(self._worker)

    def _pause_active_job(self) -> None:
        if self._worker:
            self._worker.request_pause()
            self.page_jobs.append_log("Pause requested; stopping at next safe checkpoint...")

    def _cancel_active_job(self) -> None:
        if self._worker:
            self._worker.request_cancel()
            self.page_jobs.append_log("Cancellation requested; stopping safely...")

    def _start_reconcile_resolve(self, lgas: list[str], resolve_missing: bool) -> None:
        if self._worker_thread and self._worker_thread.isRunning():
            QMessageBox.warning(
                self,
                "Task Running",
                "An extraction or reconciliation task is already running. Pause or wait for it to finish first.",
            )
            return
        creds = self._get_credentials_or_warn()
        if not creds:
            return
        self._switch_page(3)
        mode_label = "Resolve Errors & Extract Missing" if resolve_missing else "Verify Site Totals"
        self.page_jobs.append_log(f"--- {mode_label} for {len(lgas)} LGA(s): {', '.join(lgas)} ---")
        self.page_jobs.set_reconcile_progress(0, f"Starting {mode_label}...")

        session_path = get_default_data_dir() / "session_state.json"
        worker = ReconcileResolveWorker(
            db=self.db,
            exports_root=Path(self.settings.exports_root_dir),
            session_state_path=session_path,
            lgas=lgas,
            login_url=self.settings.login_url,
            portal_url=self.settings.portal_url,
            state="Katsina",
            username=creds[0],
            password=creds[1],
            resolve_missing=resolve_missing,
            headless=self.settings.headless_browser,
            capture_photos=self.settings.allow_photo_capture,
        )
        self._worker = worker
        worker.progress_changed.connect(self.page_jobs.set_reconcile_progress)
        worker.log_received.connect(self.page_jobs.append_log)
        worker.finished.connect(self._on_reconcile_finished)
        worker.error_occurred.connect(self._on_reconcile_error)
        self._worker_thread = start_worker_thread(worker)

    def _on_reconcile_finished(self, summary: dict) -> None:
        self.page_jobs.set_reconcile_progress(100, "Complete")
        self.page_dashboard.refresh()
        self.page_records.refresh()
        self.page_reports.refresh()
        self.page_history.refresh()
        QMessageBox.information(
            self,
            "Reconciliation Complete",
            f"LGAs Checked: {summary.get('lgas_checked', 0)}\n"
            f"Missing Records Recovered: {summary.get('records_recovered', 0):,}\n"
            f"Errors Resolved: {summary.get('errors_resolved', 0):,}\n"
            f"Duplicates Found: {summary.get('duplicates_found', 0):,}\n\n"
            "Check the Dashboard 34-LGA Parity table for exact site vs extracted figures.",
        )

    def _on_reconcile_error(self, err: str) -> None:
        self.page_jobs.set_reconcile_progress(100, f"Stopped: {err}")
        self.page_dashboard.refresh()
        QMessageBox.warning(self, "Reconciliation Notice", err)

    def _on_job_finished(self, job: ExtractionJob) -> None:
        self.page_jobs.bind_job(job)
        self.page_dashboard.refresh()
        self.page_records.refresh()
        self.page_reports.refresh()
        self.page_history.refresh()
