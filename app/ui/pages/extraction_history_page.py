"""Extraction History & Audit Trail page."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.storage.database import DatabaseManager
from app.storage.retention import RetentionManager


class ExtractionHistoryPage(QWidget):
    """Displays historical extraction jobs, audit log entries, and administrative deletion."""

    resume_job_requested = Signal(str)  # job_id

    def __init__(self, db: DatabaseManager) -> None:
        super().__init__()
        self.db = db
        self.retention = RetentionManager(db)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(16)

        title = QLabel("Extraction History & Audit Trail")
        title.setProperty("class", "page-title")
        subtitle = QLabel("Review completed/past extraction jobs, audit logs, and manage data deletion.")
        subtitle.setProperty("class", "page-subtitle")
        root.addWidget(title)
        root.addWidget(subtitle)

        # Jobs History Table
        self.jobs_table = QTableWidget(0, 10)
        self.jobs_table.setHorizontalHeaderLabels(
            [
                "Job ID",
                "LGA",
                "Ward",
                "Start Time",
                "Duration",
                "Fetched",
                "Saved",
                "Dups",
                "Failed",
                "Status (Avg Speed)",
            ]
        )
        self.jobs_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.jobs_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.jobs_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.jobs_table.verticalHeader().setVisible(False)
        root.addWidget(self.jobs_table, 1)

        btn_row = QHBoxLayout()
        btn_inspect = QPushButton("Inspect Job Details")
        btn_inspect.setProperty("class", "secondary")
        btn_inspect.clicked.connect(self._inspect_selected)
        btn_resume = QPushButton("Resume Selected Job")
        btn_resume.setProperty("class", "primary")
        btn_resume.clicked.connect(self._resume_selected)
        btn_delete = QPushButton("Delete Selected Job & Exports")
        btn_delete.setProperty("class", "danger")
        btn_delete.clicked.connect(self._delete_selected)
        btn_refresh = QPushButton("Refresh")
        btn_refresh.setProperty("class", "secondary")
        btn_refresh.clicked.connect(self.refresh)
        btn_row.addWidget(btn_inspect)
        btn_row.addWidget(btn_resume)
        btn_row.addWidget(btn_delete)
        btn_row.addWidget(btn_refresh)
        btn_row.addStretch()
        root.addLayout(btn_row)

        audit_lbl = QLabel("Administrative Audit Log")
        audit_lbl.setProperty("class", "section-title")
        root.addWidget(audit_lbl)

        self.audit_table = QTableWidget(0, 6)
        self.audit_table.setHorizontalHeaderLabels(
            ["Timestamp", "Actor", "Action", "Job ID", "Scope", "Status"]
        )
        self.audit_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.audit_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.audit_table.verticalHeader().setVisible(False)
        root.addWidget(self.audit_table, 1)

        self.refresh()

    def refresh(self) -> None:
        from datetime import datetime

        jobs = self.db.list_jobs(limit=200)
        self.jobs_table.setRowCount(len(jobs))
        for r, job in enumerate(jobs):
            lga_label = job.current_lga or (", ".join(job.config.lgas) if job.config.lgas else "All")
            ward_label = job.current_ward or "—"
            start_str = (job.started_at or job.created_at)[:19].replace("T", " ")
            dur_str = "—"
            avg_rpm_str = ""
            if job.started_at and job.completed_at:
                try:
                    t0 = datetime.fromisoformat(job.started_at)
                    t1 = datetime.fromisoformat(job.completed_at)
                    secs = max(1, int((t1 - t0).total_seconds()))
                    h, rem = divmod(secs, 3600)
                    m, s = divmod(rem, 60)
                    dur_str = f"{h:02d}:{m:02d}:{s:02d}"
                    rpm = (job.records_saved / secs) * 60.0
                    avg_rpm_str = f" ({rpm:.1f}/m)"
                except Exception:
                    pass
            vals = [
                job.job_id,
                lga_label,
                ward_label,
                start_str,
                dur_str,
                f"{job.records_discovered:,}",
                f"{job.records_saved:,}",
                f"{job.duplicates_detected:,}",
                f"{job.failed_records_count:,}",
                f"{job.status.value}{avg_rpm_str}",
            ]
            for c, v in enumerate(vals):
                self.jobs_table.setItem(r, c, QTableWidgetItem(v))

        audits = self.db.list_audit_entries(limit=200)
        self.audit_table.setRowCount(len(audits))
        for r, a in enumerate(audits):
            vals = [
                a["created_at"][:19].replace("T", " "),
                a["actor"],
                a["action"],
                a["job_id"] or "—",
                a["scope_summary"] or "",
                a["status"] or "",
            ]
            for c, v in enumerate(vals):
                self.audit_table.setItem(r, c, QTableWidgetItem(v))

    def _inspect_selected(self) -> None:
        rows = self.jobs_table.selectionModel().selectedRows()
        if not rows:
            QMessageBox.information(self, "No Job Selected", "Select a job row to inspect.")
            return
        job_id = self.jobs_table.item(rows[0].row(), 0).text()
        job = self.db.get_job(job_id)
        if not job:
            return
        failures = self.db.get_failed_records(job_id)
        reports = self.db.list_generated_reports(job_id)
        QMessageBox.information(
            self,
            f"Job Details — {job_id}",
            f"Name: {job.config.job_name}\n"
            f"Status: {job.status.value}\n"
            f"LGAs: {', '.join(job.config.lgas) if job.config.lgas else 'All Authorized'}\n"
            f"Current Ward: {job.current_ward or '—'} ({job.current_ward_index}/{job.total_wards_in_lga})\n"
            f"Pages Completed: {job.pages_completed}\n"
            f"Fetched: {job.records_discovered:,} | Saved: {job.records_saved:,} | Dups: {job.duplicates_detected:,}\n"
            f"Failed Records: {len(failures)}\n"
            f"Generated Reports: {len(reports)}\n"
            f"Output Folder: {job.job_output_dir or '—'}",
        )

    def _resume_selected(self) -> None:
        rows = self.jobs_table.selectionModel().selectedRows()
        if not rows:
            QMessageBox.information(self, "No Job Selected", "Select a paused or failed job to resume.")
            return
        job_id = self.jobs_table.item(rows[0].row(), 0).text()
        self.resume_job_requested.emit(job_id)

    def _delete_selected(self) -> None:
        rows = self.jobs_table.selectionModel().selectedRows()
        if not rows:
            return
        job_id = self.jobs_table.item(rows[0].row(), 0).text()
        reply = QMessageBox.question(
            self,
            "Confirm Deletion",
            f"Permanently delete job '{job_id}', its extracted database records, and local export folder?",
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.retention.delete_job_and_exports(job_id)
            self.refresh()
