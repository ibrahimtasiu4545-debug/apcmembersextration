"""Download Records, Reports & Historical Exports page."""

from __future__ import annotations

import copy
import json
import os
import shutil
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config.constants import OutputFormat, TARGET_STATE
from app.config.settings import AppSettings
from app.extraction.engine import ExtractionEngine
from app.models.job import ExtractionConfig, ExtractionJob
from app.reporting.master_exporter import MasterExporter
from app.storage.database import DatabaseManager
from app.storage.json_store import (
    create_job_bundle_zip,
    get_job_lga_prefix,
    read_export_metadata,
)


class _ReportExportWorker(QThread):
    """Runs report generation and/or reports-only ZIP bundling off the GUI thread."""

    status_changed = Signal(str)
    progress_changed = Signal(int, str)
    finished_ok = Signal(str, int)
    failed = Signal(str)

    def __init__(
        self,
        db: DatabaseManager,
        exports_root: Path,
        job: ExtractionJob,
        formats: list[OutputFormat],
        ignore_quotas: bool,
        quota_config_override: Optional[ExtractionConfig],
        export_mode_meta: dict[str, Any],
        dest_zip: Optional[Path] = None,
        regenerate_before_zip: bool = True,
    ) -> None:
        super().__init__()
        self.db = db
        self.exports_root = exports_root
        self.job = job
        self.formats = formats
        self.ignore_quotas = ignore_quotas
        self.quota_config_override = quota_config_override
        self.export_mode_meta = export_mode_meta
        self.dest_zip = dest_zip
        self.regenerate_before_zip = regenerate_before_zip

    def run(self) -> None:
        try:
            generated_count = 0
            do_regen = self.regenerate_before_zip or self.dest_zip is None
            has_zip = self.dest_zip is not None

            if do_regen:
                mode_label = self.export_mode_meta.get("label", "selected mode")
                self.status_changed.emit(
                    f"Generating reports for {self.job.job_id} ({mode_label})... Please wait."
                )
                regen_end = 85 if has_zip else 100

                def _on_gen_progress(pct: int, msg: str) -> None:
                    mapped = int((max(0, min(100, pct)) / 100.0) * regen_end)
                    self.progress_changed.emit(min(99, mapped), msg)

                engine = ExtractionEngine(self.db, self.exports_root)
                paths = engine.generate_reports_for_job(
                    self.job,
                    formats=self.formats,
                    ignore_quotas=self.ignore_quotas,
                    quota_config_override=self.quota_config_override,
                    export_mode_meta=self.export_mode_meta,
                    on_progress=_on_gen_progress,
                )
                generated_count = len(paths)

            if self.dest_zip is not None:
                src_dir = Path(self.job.job_output_dir or (self.exports_root / self.job.job_id))
                zip_start = 85 if do_regen else 0
                self.status_changed.emit(
                    f"Packaging Excel, Word & By_LGA into {self.dest_zip.name}..."
                )

                def _on_zip_progress(pct: int, msg: str) -> None:
                    mapped = zip_start + int((max(0, min(100, pct)) / 100.0) * (100 - zip_start))
                    self.progress_changed.emit(min(99, mapped), msg)

                zip_count = create_job_bundle_zip(
                    src_dir,
                    self.dest_zip,
                    on_progress=_on_zip_progress,
                )
                zip_mb = self.dest_zip.stat().st_size / (1024 * 1024)
                msg = (
                    f"Reports bundle ({zip_count} files, {zip_mb:.1f} MB — Excel, Word, and By_LGA; "
                    f"excluding JSON & Photos) saved to:\n{self.dest_zip}"
                )
                self.progress_changed.emit(100, "Complete")
                self.finished_ok.emit(msg, zip_count)
            else:
                self.progress_changed.emit(100, "Complete")
                self.finished_ok.emit(
                    f"Successfully generated {generated_count} report file(s) "
                    f"({self.export_mode_meta.get('label', 'Done')}).",
                    generated_count,
                )
        except Exception as exc:
            self.failed.emit(str(exc))


class _MasterExportWorker(QThread):
    """Generates Complete Statewide Master Excel, Master Word Summary, or Combined ZIP off the GUI thread."""

    status_changed = Signal(str)
    progress_changed = Signal(int, str)
    finished_ok = Signal(str, int)
    failed = Signal(str)

    def __init__(
        self,
        db: DatabaseManager,
        exports_root: Path,
        mode: str,  # "ZIP" | "EXCEL" | "WORD"
        dest_path: Path,
    ) -> None:
        super().__init__()
        self.db = db
        self.exports_root = exports_root
        self.mode = mode
        self.dest_path = dest_path

    def run(self) -> None:
        try:
            exporter = MasterExporter(self.db)
            if self.mode == "ZIP":
                staging = self.exports_root / "Master_Complete_State_Report"
                res = exporter.export_complete_bundle(
                    dest_zip_path=self.dest_path,
                    staging_dir=staging,
                    on_progress=lambda p, m: self.progress_changed.emit(p, m),
                )
                mb = self.dest_path.stat().st_size / (1024 * 1024)
                msg = (
                    f"Complete {TARGET_STATE} State Excel + Word Bundle saved ({mb:.1f} MB):\n"
                    f"{self.dest_path}\n\n"
                    f"Unique Members: {res['total_members']:,} across {res['total_lgas']} LGA(s)\n"
                    f"With Email: {res['with_email']:,} | With Account No.: {res['with_account']:,}"
                )
                self.finished_ok.emit(msg, res["total_members"])
            elif self.mode == "EXCEL":
                members = self.db.get_all_unique_members()
                analytics = exporter.compute_analytics(members)
                exporter.generate_master_excel(
                    self.dest_path,
                    members=members,
                    analytics=analytics,
                    on_progress=lambda p, m: self.progress_changed.emit(p, m),
                )
                mb = self.dest_path.stat().st_size / (1024 * 1024)
                msg = (
                    f"Master Excel Workbook saved ({mb:.1f} MB):\n{self.dest_path}\n\n"
                    f"Unique Members: {analytics['total_members']:,} across {analytics['total_lgas']} LGA(s)\n"
                    f"With Email: {analytics['with_email']:,} | With Account No.: {analytics['with_account']:,}"
                )
                self.finished_ok.emit(msg, analytics["total_members"])
            else:
                members = self.db.get_all_unique_members()
                analytics = exporter.compute_analytics(members)
                exporter.generate_master_word_summary(
                    self.dest_path,
                    members=members,
                    analytics=analytics,
                    on_progress=lambda p, m: self.progress_changed.emit(p, m),
                )
                mb = self.dest_path.stat().st_size / (1024 * 1024)
                msg = (
                    f"Master Word Summary Report saved ({mb:.1f} MB):\n{self.dest_path}\n\n"
                    f"Unique Members: {analytics['total_members']:,} across {analytics['total_lgas']} LGA(s)\n"
                    f"With Email: {analytics['with_email']:,} | With Account No.: {analytics['with_account']:,}"
                )
                self.finished_ok.emit(msg, analytics["total_members"])
        except Exception as exc:
            self.failed.emit(str(exc))


class ReportsExportsPage(QWidget):
    """Download extracted records, Excel/Word/JSON reports, and historical job bundles."""

    def __init__(self, db: DatabaseManager, settings: AppSettings) -> None:
        super().__init__()
        self.db = db
        self.settings = settings
        self._worker: Optional[_ReportExportWorker] = None
        self._is_busy = False
        self._jobs_by_id: dict[str, ExtractionJob] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(14)

        title = QLabel("Download Records & Export History")
        title.setProperty("class", "page-title")
        subtitle = QLabel(
            "Browse past extraction jobs, choose All Members or a Quota, generate LGA-named Excel/Word reports, "
            "and download reports-only ZIP bundles (excluding JSON & Photos)."
        )
        subtitle.setProperty("class", "page-subtitle")
        subtitle.setWordWrap(True)
        root.addWidget(title)
        root.addWidget(subtitle)

        # Complete Statewide Single Download Card (All Extracted LGAs)
        master_card = QFrame()
        master_card.setProperty("class", "card")
        master_lay = QVBoxLayout(master_card)
        master_lay.setContentsMargins(16, 14, 16, 14)
        master_lay.setSpacing(8)

        master_hdr = QLabel(f"Complete Single Download — All Extracted {TARGET_STATE} LGAs (Master Excel & Word)")
        master_hdr.setProperty("class", "section-title")
        master_sub = QLabel(
            "Consolidates every extracted LGA into one deduplicated Master Excel & Word package with Executive Summary, "
            "LGA & Ward Summaries, Account Numbers, Emails, Phones, INEC IDs, Photos, Demographics, Duplicates & Site Parity."
        )
        master_sub.setStyleSheet("color: #475569; font-size: 12px;")
        master_sub.setWordWrap(True)
        master_lay.addWidget(master_hdr)
        master_lay.addWidget(master_sub)

        master_btns = QHBoxLayout()
        master_btns.setSpacing(10)
        self.btn_master_zip = QPushButton("Download Complete Excel + Word (.zip)")
        self.btn_master_zip.setProperty("class", "primary")
        self.btn_master_zip.clicked.connect(lambda: self._start_master_export("ZIP"))

        self.btn_master_excel = QPushButton("Download Master Excel (.xlsx)")
        self.btn_master_excel.setProperty("class", "secondary")
        self.btn_master_excel.clicked.connect(lambda: self._start_master_export("EXCEL"))

        self.btn_master_word = QPushButton("Download Master Word Summary (.docx)")
        self.btn_master_word.setProperty("class", "secondary")
        self.btn_master_word.clicked.connect(lambda: self._start_master_export("WORD"))

        master_btns.addWidget(self.btn_master_zip)
        master_btns.addWidget(self.btn_master_excel)
        master_btns.addWidget(self.btn_master_word)
        master_btns.addStretch()
        master_lay.addLayout(master_btns)
        root.addWidget(master_card)

        # Generator / Filter card
        gen_card = QFrame()
        gen_card.setProperty("class", "card")
        gen_outer = QVBoxLayout(gen_card)
        gen_outer.setContentsMargins(16, 14, 16, 14)
        gen_outer.setSpacing(10)

        # Row 1: Job, Formats, Actions
        row1 = QHBoxLayout()
        row1.setSpacing(10)

        self.cmb_job = QComboBox()
        self.cmb_job.currentIndexChanged.connect(self._on_job_changed)

        self.chk_excel = QCheckBox("Excel")
        self.chk_excel.setChecked(True)
        self.chk_word = QCheckBox("Word")
        self.chk_word.setChecked(True)
        self.chk_json = QCheckBox("JSON")
        self.chk_json.setChecked(False)

        self.btn_gen = QPushButton("Generate Reports")
        self.btn_gen.setProperty("class", "secondary")
        self.btn_gen.clicked.connect(self._generate_reports)

        self.btn_zip = QPushButton("Download Reports Bundle (.zip)")
        self.btn_zip.setProperty("class", "primary")
        self.btn_zip.setToolTip(
            "Includes Excel, Word, and By_LGA folders (excludes JSON and Photos to save space)"
        )
        self.btn_zip.clicked.connect(self._download_job_zip)

        row1.addWidget(QLabel("Extraction Job:"))
        row1.addWidget(self.cmb_job, 1)
        row1.addWidget(self.chk_excel)
        row1.addWidget(self.chk_word)
        row1.addWidget(self.chk_json)
        row1.addWidget(self.btn_gen)
        row1.addWidget(self.btn_zip)
        gen_outer.addLayout(row1)

        # Row 2: Records to Export selector (All Members vs Quota)
        row2 = QHBoxLayout()
        row2.setSpacing(10)

        self.cmb_record_mode = QComboBox()
        self.cmb_record_mode.addItem("All Members (Unfiltered)", "ALL")
        self.cmb_record_mode.addItem("Job's Saved Quota", "JOB_QUOTA")
        self.cmb_record_mode.addItem("Custom Quota (per Polling Unit)", "CUSTOM_QUOTA")
        self.cmb_record_mode.setMinimumWidth(240)
        self.cmb_record_mode.currentIndexChanged.connect(self._on_record_mode_changed)

        self.lbl_mode_summary = QLabel("Select a job to view record count and quota details.")
        self.lbl_mode_summary.setStyleSheet("color: #0B5D3B; font-size: 12px; font-weight: 500;")
        self.lbl_mode_summary.setWordWrap(True)

        row2.addWidget(QLabel("Records to Export:"))
        row2.addWidget(self.cmb_record_mode)
        row2.addWidget(self.lbl_mode_summary, 1)
        gen_outer.addLayout(row2)

        # Collapsible Custom Quota Panel
        self.custom_quota_panel = QFrame()
        self.custom_quota_panel.setObjectName("CustomQuotaPanel")
        self.custom_quota_panel.setStyleSheet(
            "#CustomQuotaPanel { background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 8px; padding: 8px; }"
        )
        cq_grid = QGridLayout(self.custom_quota_panel)
        cq_grid.setSpacing(8)
        cq_grid.addWidget(QLabel("<b>Age Group</b>"), 0, 0)
        cq_grid.addWidget(QLabel("<b>Males / PU</b>"), 0, 1)
        cq_grid.addWidget(QLabel("<b>Females / PU</b>"), 0, 2)
        cq_grid.addWidget(QLabel("<b>Row Total</b>"), 0, 3)

        self.custom_quota_rows: dict[str, tuple[QCheckBox, QSpinBox, QSpinBox, QLabel]] = {}
        age_options = [
            ("18-35", "18-35"),
            ("36-49", "36-49"),
            ("50+", "50+"),
            ("ANY", "Any Age (Random)"),
        ]
        for r_idx, (age_key, age_label) in enumerate(age_options, start=1):
            chk_age = QCheckBox(age_label)
            spn_m = QSpinBox()
            spn_m.setRange(0, 500)
            spn_m.setValue(0)
            spn_f = QSpinBox()
            spn_f.setRange(0, 500)
            spn_f.setValue(0)
            lbl_tot = QLabel("0")
            lbl_tot.setStyleSheet("font-weight: 600; color: #334155;")

            chk_age.stateChanged.connect(self._update_custom_quota_totals)
            spn_m.valueChanged.connect(lambda v, c=chk_age: self._on_custom_quota_spin(v, c))
            spn_f.valueChanged.connect(lambda v, c=chk_age: self._on_custom_quota_spin(v, c))

            cq_grid.addWidget(chk_age, r_idx, 0)
            cq_grid.addWidget(spn_m, r_idx, 1)
            cq_grid.addWidget(spn_f, r_idx, 2)
            cq_grid.addWidget(lbl_tot, r_idx, 3)
            self.custom_quota_rows[age_key] = (chk_age, spn_m, spn_f, lbl_tot)

        max_row = len(age_options) + 1
        self.spn_custom_max_pu = QSpinBox()
        self.spn_custom_max_pu.setRange(0, 10000)
        self.spn_custom_max_pu.setValue(0)
        self.spn_custom_max_pu.setSpecialValueText("No limit")
        self.spn_custom_max_pu.valueChanged.connect(self._update_custom_quota_totals)

        self.lbl_custom_quota_total = QLabel("Custom Total per PU: 0 (0 Males, 0 Females)")
        self.lbl_custom_quota_total.setStyleSheet("font-weight: 700; color: #0B5D3B;")

        cq_grid.addWidget(QLabel("Max Members / PU (fallback):"), max_row, 0)
        cq_grid.addWidget(self.spn_custom_max_pu, max_row, 1)
        cq_grid.addWidget(self.lbl_custom_quota_total, max_row, 2, 1, 2)

        self.custom_quota_panel.setVisible(False)
        gen_outer.addWidget(self.custom_quota_panel)

        # Progress bar & status line (hidden when idle)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFormat("%p%")
        self.progress_bar.setFixedHeight(22)
        self.progress_bar.setVisible(False)
        self.lbl_export_status = QLabel("")
        self.lbl_export_status.setStyleSheet("color: #1E293B; font-size: 12px; font-weight: 500;")
        self.lbl_export_status.setVisible(False)
        gen_outer.addWidget(self.progress_bar)
        gen_outer.addWidget(self.lbl_export_status)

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
        self.history_table.setMaximumHeight(170)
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
        self.btn_download = QPushButton("Download / Save Selected File...")
        self.btn_download.setProperty("class", "primary")
        self.btn_download.clicked.connect(self._download_selected_file)

        self.btn_open = QPushButton("Open Containing Folder")
        self.btn_open.setProperty("class", "secondary")
        self.btn_open.clicked.connect(self._open_selected_folder)

        self.btn_refresh = QPushButton("Refresh")
        self.btn_refresh.setProperty("class", "secondary")
        self.btn_refresh.clicked.connect(self.refresh)

        btn_row.addWidget(self.btn_download)
        btn_row.addWidget(self.btn_open)
        btn_row.addWidget(self.btn_refresh)
        btn_row.addStretch()
        root.addLayout(btn_row)

        self.refresh()

    def refresh(self) -> None:
        prev_job_id = self.cmb_job.currentData() or ""
        self.cmb_job.blockSignals(True)
        self.cmb_job.clear()
        self.cmb_job.addItem("All Extraction Jobs", "")
        jobs = self.db.list_jobs(limit=100)
        self._jobs_by_id = {j.job_id: j for j in jobs}
        for job in jobs:
            self.cmb_job.addItem(f"{job.job_id} — {job.config.job_name}", job.job_id)
        if prev_job_id:
            idx = self.cmb_job.findData(prev_job_id)
            if idx >= 0:
                self.cmb_job.setCurrentIndex(idx)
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

        self._update_mode_summary()
        self._refresh_reports_table()

    def _on_job_changed(self) -> None:
        self._update_mode_summary()
        self._refresh_reports_table()

    def _on_history_row_selected(self) -> None:
        rows = self.history_table.selectionModel().selectedRows()
        if not rows:
            return
        job_id = self.history_table.item(rows[0].row(), 0).text()
        idx = self.cmb_job.findData(job_id)
        if idx >= 0:
            self.cmb_job.setCurrentIndex(idx)

    def _on_record_mode_changed(self) -> None:
        mode = self.cmb_record_mode.currentData()
        self.custom_quota_panel.setVisible(mode == "CUSTOM_QUOTA")
        self._update_mode_summary()

    def _on_custom_quota_spin(self, val: int, chk: QCheckBox) -> None:
        if val > 0 and not chk.isChecked():
            chk.blockSignals(True)
            chk.setChecked(True)
            chk.blockSignals(False)
        self._update_custom_quota_totals()

    def _update_custom_quota_totals(self) -> None:
        tot_m = 0
        tot_f = 0
        for _age_key, (chk, spn_m, spn_f, lbl_tot) in self.custom_quota_rows.items():
            m = spn_m.value() if chk.isChecked() else 0
            f = spn_f.value() if chk.isChecked() else 0
            lbl_tot.setText(str(m + f))
            tot_m += m
            tot_f += f
        if tot_m + tot_f > 0:
            self.lbl_custom_quota_total.setText(
                f"Custom Total per PU: {tot_m + tot_f} ({tot_m} Males, {tot_f} Females)"
            )
        elif self.spn_custom_max_pu.value() > 0:
            self.lbl_custom_quota_total.setText(
                f"Custom Max per PU: {self.spn_custom_max_pu.value()} (no gender/age split)"
            )
        else:
            self.lbl_custom_quota_total.setText("Custom Total per PU: 0 (0 Males, 0 Females)")
        self._update_mode_summary()

    @staticmethod
    def _describe_job_quota(cfg: ExtractionConfig) -> str:
        if cfg.demographic_quotas:
            parts = []
            for q in cfg.demographic_quotas:
                ag = q.get("age_group", "ANY")
                m = int(q.get("males", 0) or 0)
                f = int(q.get("females", 0) or 0)
                parts.append(f"{ag}: {m}M/{f}F")
            return ", ".join(parts) + " per PU"
        if cfg.male_count_per_pu > 0 or cfg.female_count_per_pu > 0:
            return f"{cfg.male_count_per_pu}M/{cfg.female_count_per_pu}F per PU"
        if cfg.members_per_polling_unit:
            return f"Max {cfg.members_per_polling_unit} per PU"
        if cfg.gender or cfg.age_group:
            return f"Filter: {cfg.gender or 'All Genders'}, {cfg.age_group or 'All Ages'}"
        return "No quota (all saved members)"

    def _update_mode_summary(self) -> None:
        job_id = self.cmb_job.currentData() or ""
        job = self._jobs_by_id.get(job_id)
        if not job:
            self.lbl_mode_summary.setText("Select a specific job to generate or download reports.")
            return
        mode = self.cmb_record_mode.currentData()
        if mode == "ALL":
            self.lbl_mode_summary.setText(
                f"Will export all {job.records_saved:,} saved members (unfiltered)."
            )
        elif mode == "JOB_QUOTA":
            self.lbl_mode_summary.setText(
                f"Saved DB: {job.records_saved:,}  |  Job quota: {self._describe_job_quota(job.config)}"
            )
        else:
            quotas = self._collect_custom_quotas()
            max_pu = self.spn_custom_max_pu.value()
            if quotas:
                parts = [f"{q['age_group']}: {q['males']}M/{q['females']}F" for q in quotas]
                desc = ", ".join(parts) + " per PU"
            elif max_pu > 0:
                desc = f"Max {max_pu} per PU"
            else:
                desc = "Specify at least one age/gender quota or Max Members / PU below"
            self.lbl_mode_summary.setText(f"Saved DB: {job.records_saved:,}  |  Custom: {desc}")

    def _collect_custom_quotas(self) -> list[dict]:
        quotas: list[dict] = []
        for age_key, (chk, spn_m, spn_f, _lbl) in self.custom_quota_rows.items():
            if chk.isChecked():
                m = spn_m.value()
                f = spn_f.value()
                if m > 0 or f > 0:
                    quotas.append({"age_group": age_key, "males": m, "females": f})
        return quotas

    def _build_export_selection(
        self,
        job: ExtractionJob,
    ) -> Optional[tuple[bool, Optional[ExtractionConfig], dict[str, Any], str]]:
        """Return (ignore_quotas, quota_override, mode_meta, zip_mode_tag) or None if invalid."""
        mode = self.cmb_record_mode.currentData()
        if mode == "ALL":
            return (
                True,
                None,
                {"mode": "ALL", "signature": "ALL", "label": "All Members (Unfiltered)"},
                "All_Members",
            )
        if mode == "JOB_QUOTA":
            sig_payload = {
                "demographic_quotas": job.config.demographic_quotas,
                "members_per_polling_unit": job.config.members_per_polling_unit,
                "male_count_per_pu": job.config.male_count_per_pu,
                "female_count_per_pu": job.config.female_count_per_pu,
                "gender": job.config.gender,
                "age_group": job.config.age_group,
            }
            return (
                False,
                None,
                {
                    "mode": "JOB_QUOTA",
                    "signature": "JOB:" + json.dumps(sig_payload, sort_keys=True),
                    "label": f"Job Quota ({self._describe_job_quota(job.config)})",
                },
                "Quota",
            )

        # CUSTOM_QUOTA
        quotas = self._collect_custom_quotas()
        max_pu = self.spn_custom_max_pu.value()
        if not quotas and max_pu <= 0:
            QMessageBox.warning(
                self,
                "Custom Quota Required",
                "Check at least one age group with Males/Females > 0, or set Max Members / PU > 0.",
            )
            return None

        override_cfg = copy.deepcopy(job.config)
        override_cfg.demographic_quotas = quotas
        override_cfg.members_per_polling_unit = max_pu if max_pu > 0 else None
        override_cfg.male_count_per_pu = 0
        override_cfg.female_count_per_pu = 0
        sig_payload = {
            "demographic_quotas": quotas,
            "members_per_polling_unit": override_cfg.members_per_polling_unit,
        }
        return (
            False,
            override_cfg,
            {
                "mode": "CUSTOM_QUOTA",
                "signature": "CUSTOM:" + json.dumps(sig_payload, sort_keys=True),
                "label": f"Custom Quota ({self._describe_job_quota(override_cfg)})",
            },
            "Custom_Quota",
        )

    def _set_busy(self, busy: bool, status_text: str = "") -> None:
        self._is_busy = busy
        self.btn_gen.setEnabled(not busy)
        self.btn_zip.setEnabled(not busy)
        self.btn_master_zip.setEnabled(not busy)
        self.btn_master_excel.setEnabled(not busy)
        self.btn_master_word.setEnabled(not busy)
        self.btn_download.setEnabled(not busy)
        self.btn_refresh.setEnabled(not busy)
        self.cmb_job.setEnabled(not busy)
        self.cmb_record_mode.setEnabled(not busy)
        self.chk_excel.setEnabled(not busy)
        self.chk_word.setEnabled(not busy)
        self.chk_json.setEnabled(not busy)
        self.custom_quota_panel.setEnabled(not busy)
        if busy:
            self.progress_bar.setValue(0)
        self.progress_bar.setVisible(busy)
        self.lbl_export_status.setVisible(busy or bool(status_text))
        self.lbl_export_status.setText(status_text)

    def _on_worker_progress(self, pct: int, message: str) -> None:
        clamped = max(0, min(100, pct))
        self.progress_bar.setValue(clamped)
        self.lbl_export_status.setText(f"{clamped}% — {message}")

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

    def _selected_formats(self) -> list[OutputFormat]:
        formats: list[OutputFormat] = []
        if self.chk_excel.isChecked():
            formats.append(OutputFormat.EXCEL)
        if self.chk_word.isChecked():
            formats.append(OutputFormat.WORD)
        if self.chk_json.isChecked():
            formats.append(OutputFormat.JSON)
        return formats

    def _generate_reports(self) -> None:
        if self._is_busy or (self._worker and self._worker.isRunning()):
            QMessageBox.information(
                self,
                "Export In Progress",
                "Another report generation or download is already running. Please wait for it to finish.",
            )
            return
        job_id = self.cmb_job.currentData()
        if not job_id:
            QMessageBox.information(
                self, "Select a Job", "Select a specific extraction job to generate reports."
            )
            return
        job = self.db.get_job(job_id)
        if not job:
            return
        formats = self._selected_formats()
        if not formats:
            QMessageBox.warning(self, "No Format", "Select at least one format.")
            return
        selection = self._build_export_selection(job)
        if selection is None:
            return
        ignore_quotas, quota_override, mode_meta, _tag = selection

        self._set_busy(True, f"0% — Starting report generation for {job_id}...")
        self._worker = _ReportExportWorker(
            db=self.db,
            exports_root=Path(self.settings.exports_root_dir),
            job=job,
            formats=formats,
            ignore_quotas=ignore_quotas,
            quota_config_override=quota_override,
            export_mode_meta=mode_meta,
            dest_zip=None,
            regenerate_before_zip=True,
        )
        self._worker.status_changed.connect(self.lbl_export_status.setText)
        self._worker.progress_changed.connect(self._on_worker_progress)
        self._worker.finished_ok.connect(self._on_worker_finished)
        self._worker.failed.connect(self._on_worker_failed)
        self._worker.start()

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
        if self._is_busy or (self._worker and self._worker.isRunning()):
            QMessageBox.information(
                self,
                "Export In Progress",
                "Another report generation or download is already running. Please wait for it to finish.",
            )
            return
        job_id = self.cmb_job.currentData()
        if not job_id:
            QMessageBox.information(self, "Select a Job", "Select a specific extraction job first.")
            return
        job = self.db.get_job(job_id)
        if not job:
            return
        selection = self._build_export_selection(job)
        if selection is None:
            return
        ignore_quotas, quota_override, mode_meta, mode_tag = selection

        exports_root = Path(self.settings.exports_root_dir)
        src_dir = Path(job.job_output_dir or (exports_root / job.job_id))
        lga_prefix = get_job_lga_prefix(job)

        default_zip = str(
            Path.home() / "Downloads" / f"{job_id}_{lga_prefix}_{mode_tag}_Reports.zip"
        )
        dest_zip_str, _ = QFileDialog.getSaveFileName(
            self, "Save Reports Bundle (.zip)", default_zip, "ZIP Archives (*.zip)"
        )
        if not dest_zip_str:
            return

        # Regenerate automatically if reports on disk are missing or do not match the selected mode/quota
        existing_meta = read_export_metadata(src_dir)
        has_excel = (src_dir / "Excel").is_dir() and any((src_dir / "Excel").glob("*.xlsx"))
        has_word = (src_dir / "Word").is_dir() and any((src_dir / "Word").glob("*.docx"))
        matches_selection = (
            existing_meta is not None
            and existing_meta.get("signature") == mode_meta["signature"]
            and has_excel
            and has_word
        )

        zip_formats = [OutputFormat.EXCEL, OutputFormat.WORD]
        if self.chk_json.isChecked():
            zip_formats.append(OutputFormat.JSON)

        self._set_busy(True, f"0% — Preparing {Path(dest_zip_str).name}...")
        self._worker = _ReportExportWorker(
            db=self.db,
            exports_root=exports_root,
            job=job,
            formats=zip_formats,
            ignore_quotas=ignore_quotas,
            quota_config_override=quota_override,
            export_mode_meta=mode_meta,
            dest_zip=Path(dest_zip_str),
            regenerate_before_zip=not matches_selection,
        )
        self._worker.status_changed.connect(self.lbl_export_status.setText)
        self._worker.progress_changed.connect(self._on_worker_progress)
        self._worker.finished_ok.connect(self._on_worker_finished)
        self._worker.failed.connect(self._on_worker_failed)
        self._worker.start()

    def _start_master_export(self, mode: str) -> None:
        if self._is_busy or (self._worker and self._worker.isRunning()):
            QMessageBox.information(
                self,
                "Export In Progress",
                "Another report generation or download is already running. Please wait for it to finish.",
            )
            return
        if mode == "ZIP":
            default_path = str(
                Path.home() / "Downloads" / f"{TARGET_STATE}_State_Complete_Excel_Word_Bundle.zip"
            )
            dest_str, _ = QFileDialog.getSaveFileName(
                self, "Save Complete Excel + Word Bundle (.zip)", default_path, "ZIP Archives (*.zip)"
            )
        elif mode == "EXCEL":
            default_path = str(
                Path.home() / "Downloads" / f"{TARGET_STATE}_State_Complete_APC_Membership_Report.xlsx"
            )
            dest_str, _ = QFileDialog.getSaveFileName(
                self, "Save Complete Master Excel (.xlsx)", default_path, "Excel Workbooks (*.xlsx)"
            )
        else:
            default_path = str(
                Path.home() / "Downloads" / f"{TARGET_STATE}_State_Complete_APC_Summary_Report.docx"
            )
            dest_str, _ = QFileDialog.getSaveFileName(
                self, "Save Complete Master Word Summary (.docx)", default_path, "Word Documents (*.docx)"
            )
        if not dest_str:
            return

        self._set_busy(True, f"0% — Building Complete {TARGET_STATE} State {mode} report...")
        self._worker = _MasterExportWorker(
            db=self.db,
            exports_root=Path(self.settings.exports_root_dir),
            mode=mode,
            dest_path=Path(dest_str),
        )
        self._worker.status_changed.connect(self.lbl_export_status.setText)
        self._worker.progress_changed.connect(self._on_worker_progress)
        self._worker.finished_ok.connect(self._on_worker_finished)
        self._worker.failed.connect(self._on_worker_failed)
        self._worker.start()

    def _on_worker_finished(self, message: str, _count: int) -> None:
        self._set_busy(False, "")
        self._refresh_reports_table()
        QMessageBox.information(self, "Export Complete", message)

    def _on_worker_failed(self, error_msg: str) -> None:
        self._set_busy(False, "")
        QMessageBox.critical(self, "Export Failed", f"Could not complete export:\n{error_msg}")

    def _open_selected_folder(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        file_path = Path(self.table.item(rows[0].row(), 4).text())
        folder = (
            file_path.parent
            if file_path.parent.exists()
            else Path(self.settings.exports_root_dir)
        )
        os.startfile(str(folder))
