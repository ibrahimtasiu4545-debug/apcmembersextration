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
        self.jobs_table = QTableWidget(0, 6)
        self.jobs_table.setHorizontalHeaderLabels(
            ["Job ID", "Job Name", "Status", "Saved", "Failed", "Created At"]
        )
        self.jobs_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.jobs_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.jobs_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.jobs_table.verticalHeader().setVisible(False)
        root.addWidget(self.jobs_table, 1)

        btn_row = QHBoxLayout()
        btn_resume = QPushButton("Resume Selected Job")
        btn_resume.setProperty("class", "primary")
        btn_resume.clicked.connect(self._resume_selected)
        btn_delete = QPushButton("Delete Selected Job & Exports")
        btn_delete.setProperty("class", "danger")
        btn_delete.clicked.connect(self._delete_selected)
        btn_refresh = QPushButton("Refresh")
        btn_refresh.setProperty("class", "secondary")
        btn_refresh.clicked.connect(self.refresh)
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
        jobs = self.db.list_jobs(limit=200)
        self.jobs_table.setRowCount(len(jobs))
        for r, job in enumerate(jobs):
            vals = [
                job.job_id,
                job.config.job_name,
                job.status.value,
                str(job.records_saved),
                str(job.failed_records_count),
                job.created_at[:19].replace("T", " "),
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
