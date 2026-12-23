"""Extraction Jobs & Live Progress Monitoring page."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config.constants import JobStatus
from app.extraction.metrics import JobTelemetry
from app.models.job import ExtractionJob
from app.storage.database import DatabaseManager


class ExtractionJobsPage(QWidget):
    """Displays active extraction job progress, controls (Start/Pause/Resume/Cancel), logs, and failures."""

    pause_requested = Signal()
    resume_requested = Signal(str)  # job_id
    cancel_requested = Signal()
    resolve_errors_requested = Signal(list)  # list[str] of LGAs

    def __init__(self, db: DatabaseManager) -> None:
        super().__init__()
        self.db = db
        self._active_job_id: Optional[str] = None
        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._update_elapsed_display)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(16)

        hdr = QHBoxLayout()
        t_col = QVBoxLayout()
        title = QLabel("Extraction Jobs & Live Monitor")
        title.setProperty("class", "page-title")
        subtitle = QLabel("Monitor active extraction progress, control execution, and inspect failed items.")
        subtitle.setProperty("class", "page-subtitle")
        t_col.addWidget(title)
        t_col.addWidget(subtitle)
        hdr.addLayout(t_col, 1)

        self.btn_pause = QPushButton("Pause")
        self.btn_pause.setProperty("class", "secondary")
        self.btn_pause.setEnabled(False)
        self.btn_pause.clicked.connect(self.pause_requested.emit)

        self.btn_resume = QPushButton("Resume Selected")
        self.btn_resume.setProperty("class", "primary")
        self.btn_resume.setEnabled(False)
        self.btn_resume.clicked.connect(self._on_resume_clicked)

        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setProperty("class", "danger")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self.cancel_requested.emit)

        hdr.addWidget(self.btn_pause)
        hdr.addWidget(self.btn_resume)
        hdr.addWidget(self.btn_cancel)
        root.addLayout(hdr)

        # Progress Card
        prog_card = QFrame()
        prog_card.setProperty("class", "card")
        prog_lay = QVBoxLayout(prog_card)
        prog_lay.setContentsMargins(18, 16, 18, 16)
        prog_lay.setSpacing(10)

        self.lbl_job_header = QLabel("No active extraction job.")
        self.lbl_job_header.setProperty("class", "section-title")
        prog_lay.addWidget(self.lbl_job_header)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        prog_lay.addWidget(self.progress_bar)

        # 4 Telemetry Sub-Panels (Extraction, Performance & ETA, Photos, Database)
        metrics_grid = QGridLayout()
        self.lbl_lga = QLabel("Current LGA: —")
        self.lbl_ward = QLabel("Current Ward: —")
        self.lbl_ward_progress = QLabel("Wards in LGA: 0 / 0  (Covered: 0)")
        self.lbl_pu = QLabel("Current Polling Unit: —")
        self.lbl_page = QLabel("Current Page: 0  (Done: 0)")
        self.lbl_accounting = QLabel("Fetched: 0 | Parsed: 0 | Saved: 0 | Dups: 0 | Failed: 0")

        self.lbl_speed = QLabel("Speed: 0.0 rec/min (Avg: 0.0)")
        self.lbl_eta = QLabel("ETA: Calculating ETA...")
        self.lbl_eta.setStyleSheet("font-weight: 600; color: #0B5D3B;")
        self.lbl_elapsed = QLabel("Elapsed: 00:00:00")
        self.lbl_concurrency = QLabel("Concurrency: 5 (2–15, Max: 5)")
        self.lbl_requests = QLabel("Requests: 0 ok / 0 fail / 0 retry (Avg: 0 ms)")

        self.lbl_photos = QLabel("Photos: 0 discovered | 0 done | 0 pending | 0 failed (0%)")
        self.lbl_db_status = QLabel("DB: WAL Active | Batch: 100 | Status: Idle")
        self.lbl_checkpoint = QLabel("Last Checkpoint: — | DB Errors: 0")

        telemetry_labels = [
            self.lbl_lga,
            self.lbl_ward,
            self.lbl_ward_progress,
            self.lbl_pu,
            self.lbl_page,
            self.lbl_elapsed,
            self.lbl_accounting,
            self.lbl_speed,
            self.lbl_eta,
            self.lbl_concurrency,
            self.lbl_requests,
            self.lbl_photos,
            self.lbl_db_status,
            self.lbl_checkpoint,
        ]
        for idx, lbl in enumerate(telemetry_labels):
            metrics_grid.addWidget(lbl, idx // 2, idx % 2)
        prog_lay.addLayout(metrics_grid)
        root.addWidget(prog_card)

        # Live Log & Failed Records split
        split = QHBoxLayout()
        log_card = QFrame()
        log_card.setProperty("class", "card")
        log_lay = QVBoxLayout(log_card)
        log_lay.setContentsMargins(14, 14, 14, 14)
        log_title = QLabel("Live Execution Log")
        log_title.setProperty("class", "section-title")
        log_lay.addWidget(log_title)
        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        log_lay.addWidget(self.log_box)
        split.addWidget(log_card, 1)

        fail_card = QFrame()
        fail_card.setProperty("class", "card")
        fail_lay = QVBoxLayout(fail_card)
        fail_lay.setContentsMargins(14, 14, 14, 14)
        fail_hdr = QHBoxLayout()
        fail_title = QLabel("Failed Records")
        fail_title.setProperty("class", "section-title")
        fail_hdr.addWidget(fail_title)
        fail_hdr.addStretch()
        self.btn_resolve_failed = QPushButton("Resolve Errors && Missing")
        self.btn_resolve_failed.setProperty("class", "primary")
        self.btn_resolve_failed.clicked.connect(self._on_resolve_failed_clicked)
        fail_hdr.addWidget(self.btn_resolve_failed)
        fail_lay.addLayout(fail_hdr)

        self.fail_table = QTableWidget(0, 5)
        self.fail_table.setHorizontalHeaderLabels(["Member ID", "LGA / Ward", "Stage", "Status", "Error"])
        self.fail_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.fail_table.verticalHeader().setVisible(False)
        fail_lay.addWidget(self.fail_table)
        split.addWidget(fail_card, 1)

        root.addLayout(split, 1)

    def bind_job(self, job: ExtractionJob) -> None:
        self._active_job_id = job.job_id
        self.lbl_job_header.setText(
            f"{job.job_id} — {job.config.job_name}  [{job.status.value}]"
        )
        self.lbl_lga.setText(f"Current LGA: {job.current_lga or '—'}")
        self.lbl_ward.setText(f"Current Ward: {job.current_ward or '—'}")
        self.lbl_ward_progress.setText(
            f"Wards in LGA: {job.current_ward_index} / {job.total_wards_in_lga}  (Covered: {job.wards_covered_total})"
        )
        self.lbl_pu.setText(f"Current Polling Unit: {job.current_polling_unit or '—'}")
        self.lbl_page.setText(f"Current Page: {job.current_page}  (Done: {job.pages_completed})")
        self.lbl_accounting.setText(
            f"Fetched: {job.records_discovered:,} | Saved: {job.records_saved:,} | "
            f"Dups: {job.duplicates_detected:,} | Failed: {job.failed_records_count:,}"
        )

        if job.status in (JobStatus.COMPLETED, JobStatus.COMPLETED_WITH_ERRORS):
            self.progress_bar.setValue(100)
        elif job.config.sample_limit:
            pct = min(100, int((job.records_saved / max(1, job.config.sample_limit)) * 100))
            self.progress_bar.setValue(pct)
        elif (
            job.config.members_per_polling_unit
            or job.config.male_count_per_pu > 0
            or job.config.female_count_per_pu > 0
            or job.config.demographic_quotas
        ) and job.total_polling_units_estimated > 0:
            if job.config.demographic_quotas:
                per_pu_target = sum(
                    int(q.get("males", 0) or 0) + int(q.get("females", 0) or 0)
                    for q in job.config.demographic_quotas
                ) or (job.config.members_per_polling_unit or 1)
            elif job.config.male_count_per_pu > 0 or job.config.female_count_per_pu > 0:
                per_pu_target = job.config.male_count_per_pu + job.config.female_count_per_pu
            else:
                per_pu_target = job.config.members_per_polling_unit or 1
            est_total = job.total_polling_units_estimated * per_pu_target
            pct = min(99, int((job.records_saved / max(1, est_total)) * 100))
            self.progress_bar.setValue(pct)
        elif job.total_wards_in_lga > 0:
            completed_wards = max(0, job.current_ward_index - 1)
            pct = min(99, int((completed_wards / job.total_wards_in_lga) * 100))
            self.progress_bar.setValue(pct)
        elif job.total_pages_estimated > 0:
            pct = min(99, int((job.pages_completed / job.total_pages_estimated) * 100))
            self.progress_bar.setValue(pct)

        is_running = job.status == JobStatus.RUNNING
        can_resume = job.status in (JobStatus.PAUSED, JobStatus.WAITING_VERIFICATION, JobStatus.FAILED)
        self.btn_pause.setEnabled(is_running)
        self.btn_cancel.setEnabled(is_running)
        self.btn_resume.setEnabled(can_resume)

        if is_running and not self._elapsed_timer.isActive():
            self._elapsed_timer.start()
        elif not is_running and self._elapsed_timer.isActive():
            self._elapsed_timer.stop()

        self._refresh_failures(job.job_id)

    def bind_telemetry(self, t: JobTelemetry) -> None:
        """Update live speed, ETA, concurrency, photo queue, and DB batch metrics."""
        self.lbl_accounting.setText(
            f"Fetched: {t.records_fetched:,} | Parsed: {t.records_parsed:,} | "
            f"Saved: {t.records_committed:,} | Dups: {t.duplicates_skipped:,} | "
            f"Failed: {t.records_failed:,} | Retry: {t.records_retrying:,}"
        )
        self.lbl_speed.setText(
            f"Speed: {t.current_rpm:.1f} rec/min  (Avg: {t.avg_rpm:.1f} rec/min)"
        )
        eta_extra = (
            f" | Est. Finish: {t.eta_completion_time} ({t.eta_confidence})"
            if t.eta_seconds is not None
            else f" ({t.eta_confidence})"
        )
        self.lbl_eta.setText(f"ETA: {t.eta_display}{eta_extra}")
        self.lbl_concurrency.setText(
            f"Concurrency: {t.current_concurrency} ({t.min_concurrency}–{t.max_concurrency}, Max: {t.max_concurrency_reached})"
        )
        self.lbl_requests.setText(
            f"Requests: {t.requests_ok:,} ok / {t.requests_failed:,} fail / {t.requests_retried:,} retry "
            f"(Avg: {t.avg_detail_ms:.0f} ms)"
        )
        self.lbl_photos.setText(
            f"Photos: {t.photos_discovered:,} found | {t.photos_processed:,} done | "
            f"{t.photos_pending:,} pending | {t.photos_failed:,} failed ({t.photo_completion_pct:.1f}%)"
        )
        self.lbl_db_status.setText(
            f"DB: {t.db_persistence_status} | Batch: {t.db_batch_size} | {t.db_last_batch_status}"
        )
        self.lbl_checkpoint.setText(
            f"Last Checkpoint: {t.last_checkpoint} | DB Errors: {t.db_write_errors}"
        )
        if t.ward_progress_pct > 0:
            self.progress_bar.setValue(int(t.ward_progress_pct))
            self.progress_bar.setFormat(f"{t.ward_progress_pct:.1f}% (Current Ward)")

    def append_log(self, message: str) -> None:
        self.log_box.appendPlainText(message)

    def _refresh_failures(self, job_id: str) -> None:
        failures = self.db.get_failed_records(job_id)
        self.fail_table.setRowCount(len(failures))
        for r, f in enumerate(failures):
            self.fail_table.setItem(r, 0, QTableWidgetItem(f.member_id or "—"))
            self.fail_table.setItem(r, 1, QTableWidgetItem(f"{f.lga or ''} / {f.ward or ''}"))
            self.fail_table.setItem(r, 2, QTableWidgetItem(f.stage))
            self.fail_table.setItem(r, 3, QTableWidgetItem("Resolved" if f.resolved else "Unresolved"))
            self.fail_table.setItem(r, 4, QTableWidgetItem(f.error_message))

    def _on_resolve_failed_clicked(self) -> None:
        lgas: list[str] = []
        if self._active_job_id:
            failures = self.db.get_failed_records(self._active_job_id, unresolved_only=True)
            lgas = sorted({f.lga for f in failures if f.lga})
            if not lgas:
                job = self.db.get_job(self._active_job_id)
                if job and job.config.lgas:
                    lgas = list(job.config.lgas)
                elif job and job.current_lga:
                    lgas = [job.current_lga]
        if not lgas:
            all_unres = self.db.get_failed_records(unresolved_only=True)
            lgas = sorted({f.lga for f in all_unres if f.lga})
        if not lgas:
            QMessageBox.information(self, "No Errors Found", "There are no unresolved LGA errors to fix.")
            return
        if len(lgas) > 1:
            choice, ok = QInputDialog.getItem(
                self,
                "Select LGA to Resolve",
                "Select ONE LGA to resolve its errors and missing records:",
                lgas,
                0,
                False,
            )
            if not ok or not choice:
                return
            lgas = [choice]
        self.resolve_errors_requested.emit(lgas)

    def set_reconcile_progress(self, pct: int, message: str) -> None:
        self.lbl_job_header.setText(f"Reconciliation & Error Resolution — {message}")
        self.progress_bar.setValue(pct)
        self.progress_bar.setFormat(f"{pct}%")
        self.btn_pause.setEnabled(pct < 100)
        self.btn_cancel.setEnabled(pct < 100)

    def _update_elapsed_display(self) -> None:
        if not self._active_job_id:
            return
        job = self.db.get_job(self._active_job_id)
        if not job or not job.started_at:
            return
        try:
            start = datetime.fromisoformat(job.started_at)
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            delta = datetime.now(timezone.utc) - start
            secs = max(0, int(delta.total_seconds()))
            h, rem = divmod(secs, 3600)
            m, s = divmod(rem, 60)
            self.lbl_elapsed.setText(f"Elapsed: {h:02d}:{m:02d}:{s:02d}")
        except Exception:
            pass

    def _on_resume_clicked(self) -> None:
        if self._active_job_id:
            self.resume_requested.emit(self._active_job_id)
