"""Download Records, Reports & Historical Exports page."""

from __future__ import annotations

import os
import shutil
import zipfile
from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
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

from app.config.constants import OutputFormat
from app.config.settings import AppSettings
from app.extraction.engine import ExtractionEngine
from app.storage.database import DatabaseManager


class ReportsExportsPage(QWidget):
    """Download extracted records, Excel/Word/JSON reports, and historical job bundles."""

    def __init__(self, db: DatabaseManager, settings: AppSettings) -> None:
        super().__init__()
        self.db = db
        self.settings = settings
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(16)

        title = QLabel("Download Records & Export History")
        title.setProperty("class", "page-title")
        subtitle = QLabel(
            "Browse past extraction jobs, generate Excel/Word/JSON reports, and download files or complete ZIP archives."
        )
        subtitle.setProperty("class", "page-subtitle")
        root.addWidget(title)
        root.addWidget(subtitle)

        # Generator / Filter bar
        gen_card = QFrame()
        gen_card.setProperty("class", "card")
        gen_lay = QHBoxLayout(gen_card)
        gen_lay.setContentsMargins(16, 14, 16, 14)

        self.cmb_job = QComboBox()
        self.cmb_job.currentIndexChanged.connect(self._refresh_reports_table)
        self.chk_json = QCheckBox("JSON")
        self.chk_json.setChecked(True)
        self.chk_excel = QCheckBox("Excel")
        self.chk_excel.setChecked(True)
        self.chk_word = QCheckBox("Word")
        self.chk_word.setChecked(True)

        btn_gen = QPushButton("Generate Reports")
        btn_gen.setProperty("class", "secondary")
        btn_gen.clicked.connect(self._generate_reports)

        btn_zip = QPushButton("Download Job Bundle (.zip)")
        btn_zip.setProperty("class", "primary")
        btn_zip.clicked.connect(self._download_job_zip)

        gen_lay.addWidget(QLabel("Extraction Job:"))
        gen_lay.addWidget(self.cmb_job, 1)
        gen_lay.addWidget(self.chk_json)
        gen_lay.addWidget(self.chk_excel)
        gen_lay.addWidget(self.chk_word)
        gen_lay.addWidget(btn_gen)
        gen_lay.addWidget(btn_zip)
        root.addWidget(gen_card)

        # Historical Extraction Jobs Summary
        hist_lbl = QLabel("Extraction Job History")
        hist_lbl.setProperty("class", "section-title")
        root.addWidget(hist_lbl)

        self.history_table = QTableWidget(0, 6)
        self.history_table.setHorizontalHeaderLabels(
            ["Job ID", "Job Name", "LGAs Scope", "Status", "Records Saved", "Created At"]
        )
        self.history_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.history_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.history_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.history_table.verticalHeader().setVisible(False)
        self.history_table.setMaximumHeight(180)
        self.history_table.itemSelectionChanged.connect(self._on_history_row_selected)
        root.addWidget(self.history_table)

        # Downloadable Report Files Table
        rep_lbl = QLabel("Available Report Files for Download")
        rep_lbl.setProperty("class", "section-title")
        root.addWidget(rep_lbl)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["Job ID", "Report Type", "Coverage", "Records", "File Path", "Created At"]
        )
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        root.addWidget(self.table, 1)

        btn_row = QHBoxLayout()
        btn_download = QPushButton("Download / Save Selected File...")
        btn_download.setProperty("class", "primary")
        btn_download.clicked.connect(self._download_selected_file)

        btn_open = QPushButton("Open Containing Folder")
        btn_open.setProperty("class", "secondary")
        btn_open.clicked.connect(self._open_selected_folder)

        btn_refresh = QPushButton("Refresh")
        btn_refresh.setProperty("class", "secondary")
        btn_refresh.clicked.connect(self.refresh)

        btn_row.addWidget(btn_download)
        btn_row.addWidget(btn_open)
        btn_row.addWidget(btn_refresh)
        btn_row.addStretch()
        root.addLayout(btn_row)

        self.refresh()

    def refresh(self) -> None:
        self.cmb_job.blockSignals(True)
        self.cmb_job.clear()
        self.cmb_job.addItem("All Extraction Jobs", "")
        jobs = self.db.list_jobs(limit=100)
        for job in jobs:
            self.cmb_job.addItem(f"{job.job_id} — {job.config.job_name}", job.job_id)
        self.cmb_job.blockSignals(False)

        self.history_table.setRowCount(len(jobs))
        for r, job in enumerate(jobs):
            scope = ", ".join(job.config.lgas) if job.config.lgas else "All 34 Katsina LGAs"
            vals = [
                job.job_id,
                job.config.job_name,
                scope,
                job.status.value,
                f"{job.records_saved:,}",
                job.created_at[:19].replace("T", " "),
            ]
            for c, val in enumerate(vals):
                self.history_table.setItem(r, c, QTableWidgetItem(val))

        self._refresh_reports_table()

    def _on_history_row_selected(self) -> None:
        rows = self.history_table.selectionModel().selectedRows()
        if not rows:
            return
        job_id = self.history_table.item(rows[0].row(), 0).text()
        idx = self.cmb_job.findData(job_id)
        if idx >= 0:
            self.cmb_job.setCurrentIndex(idx)

    def _refresh_reports_table(self) -> None:
        selected_job_id = self.cmb_job.currentData() or None
        reports = self.db.list_generated_reports(job_id=selected_job_id)
        self.table.setRowCount(len(reports))
        for r, rep in enumerate(reports):
            vals = [
                rep["job_id"],
                rep["report_type"],
                rep["coverage"],
                str(rep["record_count"]),
                rep["file_path"],
                rep["created_at"][:19].replace("T", " "),
            ]
            for c, val in enumerate(vals):
                self.table.setItem(r, c, QTableWidgetItem(val))

    def _generate_reports(self) -> None:
        job_id = self.cmb_job.currentData()
        if not job_id:
            QMessageBox.information(self, "Select a Job", "Select a specific extraction job to generate reports.")
            return
        job = self.db.get_job(job_id)
        if not job:
            return
        formats: list[OutputFormat] = []
        if self.chk_json.isChecked():
            formats.append(OutputFormat.JSON)
        if self.chk_excel.isChecked():
            formats.append(OutputFormat.EXCEL)
        if self.chk_word.isChecked():
            formats.append(OutputFormat.WORD)
        if not formats:
            QMessageBox.warning(self, "No Format", "Select at least one format.")
            return

        engine = ExtractionEngine(self.db, Path(self.settings.exports_root_dir))
        paths = engine.generate_reports_for_job(job, formats=formats)
        self._refresh_reports_table()
        QMessageBox.information(
            self, "Reports Generated", f"Successfully generated {len(paths)} report file(s)."
        )

    def _download_selected_file(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            QMessageBox.information(self, "No File Selected", "Select a report file row to download.")
            return
        src = Path(self.table.item(rows[0].row(), 4).text())
        if not src.exists():
            QMessageBox.warning(self, "File Missing", f"File not found at:\n{src}")
            return
        default_dest = str(Path.home() / "Downloads" / src.name)
        dest, _ = QFileDialog.getSaveFileName(self, "Save Report File As", default_dest)
        if dest:
            shutil.copy2(src, dest)
            QMessageBox.information(self, "Download Complete", f"Saved to:\n{dest}")

    def _download_job_zip(self) -> None:
        job_id = self.cmb_job.currentData()
        if not job_id:
            QMessageBox.information(self, "Select a Job", "Select a specific extraction job first.")
            return
        job = self.db.get_job(job_id)
        if not job or not job.job_output_dir:
            QMessageBox.warning(self, "No Exports", "No export folder found for this job.")
            return
        src_dir = Path(job.job_output_dir)
        if not src_dir.exists():
            QMessageBox.warning(self, "Folder Missing", f"Export folder does not exist:\n{src_dir}")
            return

        default_zip = str(Path.home() / "Downloads" / f"{job_id}_Reports.zip")
        dest_zip, _ = QFileDialog.getSaveFileName(
            self, "Save Complete Job Bundle (.zip)", default_zip, "ZIP Archives (*.zip)"
        )
        if not dest_zip:
            return

        with zipfile.ZipFile(dest_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            for file_path in src_dir.rglob("*"):
                if file_path.is_file():
                    zf.write(file_path, file_path.relative_to(src_dir))
        QMessageBox.information(self, "Bundle Saved", f"Complete job archive saved to:\n{dest_zip}")

    def _open_selected_folder(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        file_path = Path(self.table.item(rows[0].row(), 4).text())
        folder = file_path.parent if file_path.parent.exists() else Path(self.settings.exports_root_dir)
        os.startfile(str(folder))
