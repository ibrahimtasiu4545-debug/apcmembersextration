"""Data Matching page: upload single or multiple LGA Excel/CSV files, match against APC DB, and manage downloadable match history."""

from __future__ import annotations

import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config.constants import KATSINA_LGAS
from app.config.settings import AppSettings
from app.matching.lga_formatter import (
    discover_matched_lga_files,
    export_all_lgas_formatted_zip,
    export_formatted_lga_workbook,
)
from app.matching.matcher import (
    ColumnMapping,
    MatchReport,
    MatchRowResult,
    MemberMatcher,
    auto_detect_columns,
    inspect_spreadsheet,
)
from app.storage.database import DatabaseManager
from app.ui.widgets.stat_card import StatCard


class _MatchWorker(QThread):
    """Runs single or multi-file matching, saves report to Matching History folder, and records DB history."""

    progress_changed = Signal(int, str)
    finished_ok = Signal(object, str)  # (MatchReport, auto_saved_report_path)
    failed = Signal(str)

    def __init__(
        self,
        db: DatabaseManager,
        exports_root: Path,
        file_paths: list[Path],
        sheet_name: Optional[str],
        mapping: Optional[ColumnMapping],
        scope_lga: Optional[str],
        include_fuzzy: bool,
    ) -> None:
        super().__init__()
        self.db = db
        self.exports_root = exports_root
        self.file_paths = list(file_paths)
        self.sheet_name = sheet_name
        self.mapping = mapping
        self.scope_lga = scope_lga
        self.include_fuzzy = include_fuzzy

    def run(self) -> None:
        try:
            matcher = MemberMatcher(self.db)
            report = matcher.match_multiple_files(
                file_paths=self.file_paths,
                sheet_name_override=self.sheet_name,
                column_mapping_override=self.mapping,
                scope_lga=self.scope_lga,
                include_fuzzy_names=self.include_fuzzy,
                on_progress=lambda p, m: self.progress_changed.emit(int(p * 0.8), m),
            )

            # Auto-save report to Data_Matching_Reports so it is always downloadable from Matching History
            history_dir = self.exports_root / "Data_Matching_Reports"
            history_dir.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            if len(self.file_paths) == 1:
                base_stem = self.file_paths[0].stem
            else:
                stems = "_".join(p.stem for p in self.file_paths[:3])
                extra = f"_plus{len(self.file_paths) - 3}" if len(self.file_paths) > 3 else ""
                base_stem = f"MultiLGA_{stems}{extra}"
            auto_path = history_dir / f"{base_stem}_APC_Matched_{ts}.xlsx"

            matcher.export_match_report_excel(
                report,
                auto_path,
                on_progress=lambda p, m: self.progress_changed.emit(80 + int(p * 0.2), m),
            )
            self.db.record_match_history(
                source_files=[p.name for p in self.file_paths],
                scope_lga=report.scope_lga,
                total_uploaded=report.total_uploaded,
                matched_count=len(report.matched),
                possible_count=len(report.possible),
                unmatched_count=len(report.unmatched),
                report_path=str(auto_path),
            )
            self.finished_ok.emit(report, str(auto_path))
        except Exception as exc:
            self.failed.emit(str(exc))


class _ExportMatchWorker(QThread):
    """Exports MatchReport to a user-chosen Excel path off the GUI thread."""

    progress_changed = Signal(int, str)
    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(self, db: DatabaseManager, report: MatchReport, dest_path: Path) -> None:
        super().__init__()
        self.db = db
        self.report = report
        self.dest_path = dest_path

    def run(self) -> None:
        try:
            matcher = MemberMatcher(self.db)
            matcher.export_match_report_excel(
                self.report,
                self.dest_path,
                on_progress=lambda p, m: self.progress_changed.emit(p, m),
            )
            self.finished_ok.emit(str(self.dest_path))
        except Exception as exc:
            self.failed.emit(str(exc))


class _FormattedLgaExportWorker(QThread):
    """Exports 2-sheet formatted LGA matched Excel (or All-LGAs ZIP) off the GUI thread."""

    progress_changed = Signal(int, str)
    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        db: DatabaseManager,
        mode: str,  # "SINGLE" | "ALL_ZIP"
        lga_files: dict[str, Path],
        dest_path: Path,
        max_per_pu: int,
        selected_lga: str = "",
        staging_dir: Optional[Path] = None,
    ) -> None:
        super().__init__()
        self.db = db
        self.mode = mode
        self.lga_files = dict(lga_files)
        self.dest_path = dest_path
        self.max_per_pu = max_per_pu
        self.selected_lga = selected_lga
        self.staging_dir = staging_dir

    def run(self) -> None:
        try:
            if self.mode == "SINGLE":
                src = self.lga_files[self.selected_lga]
                self.progress_changed.emit(15, f"Formatting {self.selected_lga} (Complete + Max {self.max_per_pu}/PU)...")
                res = export_formatted_lga_workbook(
                    lga_name=self.selected_lga,
                    source_path=src,
                    output_path=self.dest_path,
                    max_per_pu=self.max_per_pu,
                    db=self.db,
                )
                self.progress_changed.emit(100, f"{self.selected_lga} ready.")
                self.finished_ok.emit(
                    f"Saved {self.selected_lga} formatted workbook to:\n{self.dest_path}\n\n"
                    f"Sheet 1 (Complete Matches): {res['complete_count']:,} members ({res['emails_count']:,} with Email)\n"
                    f"Sheet 2 (Max {self.max_per_pu} Per PU): {res['capped_count']:,} members"
                )
            else:
                staging = self.staging_dir or (self.dest_path.parent / "_lga_formatted_staging")
                res = export_all_lgas_formatted_zip(
                    lga_files=self.lga_files,
                    dest_zip=self.dest_path,
                    staging_dir=staging,
                    max_per_pu=self.max_per_pu,
                    db=self.db,
                    on_progress=lambda p, m: self.progress_changed.emit(p, m),
                )
                self.finished_ok.emit(
                    f"Saved {res['lga_count']} formatted LGA workbooks to:\n{self.dest_path}\n\n"
                    f"Total Complete Matches: {res['total_complete']:,}\n"
                    f"Total Max {self.max_per_pu}/PU Selected: {res['total_capped']:,}"
                )
        except Exception as exc:
            self.failed.emit(str(exc))


class DataMatchingPage(QWidget):
    """Upload one or multiple LGA Excel/CSV lists to match against APC members and download history reports."""

    MAX_PREVIEW_ROWS = 500

    def __init__(self, db: DatabaseManager, settings: Optional[AppSettings] = None) -> None:
        super().__init__()
        self.db = db
        self.settings = settings
        self._file_paths: list[Path] = []
        self._headers_by_sheet: dict[str, list[str]] = {}
        self._last_report: Optional[MatchReport] = None
        self._last_auto_saved_path: Optional[Path] = None
        self._history_entries: list[dict] = []
        self._discovered_lga_files: dict[str, Path] = {}
        self._worker: Optional[QThread] = None
        self._build_ui()
        self.refresh()

    def _exports_root(self) -> Path:
        if self.settings and self.settings.exports_root_dir:
            return Path(self.settings.exports_root_dir)
        return Path.cwd() / "APC_Membership_Exports"

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(14)

        title = QLabel("Data Matching — Single or Multiple LGA Files vs APC Database")
        title.setProperty("class", "page-title")
        subtitle = QLabel(
            "Upload one or multiple LGA Excel (.xlsx) / CSV files to match against your APC database "
            "(attaching Member ID, DOB, Alternate Phone, Email, Occupation & more), with downloadable Match History."
        )
        subtitle.setProperty("class", "page-subtitle")
        subtitle.setWordWrap(True)
        root.addWidget(title)
        root.addWidget(subtitle)

        # Quick Formatted LGA Download Card (Complete Matches + Max 14/PU from DATA MATCHING folder)
        fmt_card = QFrame()
        fmt_card.setProperty("class", "card")
        fmt_lay = QVBoxLayout(fmt_card)
        fmt_lay.setContentsMargins(16, 12, 16, 12)
        fmt_lay.setSpacing(8)

        fmt_hdr = QLabel("Quick Download — Select Matched LGA (2 Sheets: Complete Matches + Max 14/PU)")
        fmt_hdr.setProperty("class", "section-title")
        fmt_sub = QLabel(
            "Automatically reads matched LGA files in 'DATA MATCHING' (including files from your other machine) and "
            "exports combined Matched + Possible members with S/N, APC Member ID, NAME, Gender, DOB, INEC ID, LGA, WARD, PU, APC Polling Unit, Phone, Account, Bank & Email."
        )
        fmt_sub.setStyleSheet("color: #475569; font-size: 11.5px;")
        fmt_sub.setWordWrap(True)
        fmt_lay.addWidget(fmt_hdr)
        fmt_lay.addWidget(fmt_sub)

        fmt_row = QHBoxLayout()
        fmt_row.setSpacing(8)

        self.cmb_ready_lga = QComboBox()
        self.cmb_ready_lga.setMinimumWidth(260)

        self.spn_max_pu = QSpinBox()
        self.spn_max_pu.setRange(1, 500)
        self.spn_max_pu.setValue(14)
        self.spn_max_pu.setFixedWidth(72)

        self.btn_dl_lga = QPushButton("Download Selected LGA (.xlsx)")
        self.btn_dl_lga.setProperty("class", "primary")
        self.btn_dl_lga.setMinimumHeight(34)
        self.btn_dl_lga.clicked.connect(self._download_selected_formatted_lga)

        self.btn_dl_all_lgas = QPushButton("Download All LGAs (.zip)")
        self.btn_dl_all_lgas.setProperty("class", "secondary")
        self.btn_dl_all_lgas.setMinimumHeight(34)
        self.btn_dl_all_lgas.clicked.connect(self._download_all_formatted_lgas_zip)

        self.btn_refresh_lgas = QPushButton("Refresh LGAs")
        self.btn_refresh_lgas.setProperty("class", "secondary")
        self.btn_refresh_lgas.setMinimumHeight(34)
        self.btn_refresh_lgas.clicked.connect(self._refresh_discovered_lgas)

        fmt_row.addWidget(QLabel("Select LGA:"))
        fmt_row.addWidget(self.cmb_ready_lga, 1)
        fmt_row.addWidget(QLabel("Max / PU:"))
        fmt_row.addWidget(self.spn_max_pu)
        fmt_row.addWidget(self.btn_dl_lga)
        fmt_row.addWidget(self.btn_dl_all_lgas)
        fmt_row.addWidget(self.btn_refresh_lgas)
        fmt_lay.addLayout(fmt_row)
        root.addWidget(fmt_card)

        # Upload & Configuration Card
        cfg_card = QFrame()
        cfg_card.setProperty("class", "card")
        cfg_lay = QVBoxLayout(cfg_card)
        cfg_lay.setContentsMargins(16, 14, 16, 14)
        cfg_lay.setSpacing(10)

        # Row 1: Multi-File Upload, Add More, Clear, Sheet Selector
        file_row = QHBoxLayout()
        file_row.setSpacing(8)

        self.btn_upload = QPushButton("Upload LGA File(s)...")
        self.btn_upload.setProperty("class", "primary")
        self.btn_upload.setMinimumHeight(36)
        self.btn_upload.setToolTip("Select one or multiple LGA Excel (.xlsx) / CSV files at once")
        self.btn_upload.clicked.connect(lambda: self._browse_files(append=False))

        self.btn_add_files = QPushButton("+ Add More")
        self.btn_add_files.setProperty("class", "secondary")
        self.btn_add_files.setMinimumHeight(36)
        self.btn_add_files.setToolTip("Add additional LGA files to the current batch")
        self.btn_add_files.clicked.connect(lambda: self._browse_files(append=True))

        self.btn_clear_files = QPushButton("Clear")
        self.btn_clear_files.setProperty("class", "secondary")
        self.btn_clear_files.setMinimumHeight(36)
        self.btn_clear_files.clicked.connect(self._clear_files)

        self.ed_file_path = QLineEdit()
        self.ed_file_path.setReadOnly(True)
        self.ed_file_path.setPlaceholderText("Select one or multiple LGA Excel/CSV files to match...")

        self.cmb_sheet = QComboBox()
        self.cmb_sheet.setMinimumWidth(160)
        self.cmb_sheet.currentTextChanged.connect(self._on_sheet_changed)

        file_row.addWidget(self.btn_upload)
        file_row.addWidget(self.btn_add_files)
        file_row.addWidget(self.btn_clear_files)
        file_row.addWidget(self.ed_file_path, 1)
        file_row.addWidget(QLabel("Sheet:"))
        file_row.addWidget(self.cmb_sheet)
        cfg_lay.addLayout(file_row)

        # Row 2: Column Mapping Grid (auto-detected per file in multi-file mode)
        map_grid = QGridLayout()
        map_grid.setSpacing(8)
        self.cmb_col_name = QComboBox()
        self.cmb_col_phone = QComboBox()
        self.cmb_col_acct = QComboBox()
        self.cmb_col_lga = QComboBox()
        self.cmb_col_ward = QComboBox()
        self.cmb_scope_lga = QComboBox()
        self.cmb_scope_lga.addItem("All Extracted LGAs", "")
        for lga in KATSINA_LGAS:
            self.cmb_scope_lga.addItem(lga, lga)

        map_grid.addWidget(QLabel("Name Col:"), 0, 0)
        map_grid.addWidget(self.cmb_col_name, 0, 1)
        map_grid.addWidget(QLabel("Phone Col:"), 0, 2)
        map_grid.addWidget(self.cmb_col_phone, 0, 3)
        map_grid.addWidget(QLabel("Account Col:"), 0, 4)
        map_grid.addWidget(self.cmb_col_acct, 0, 5)

        map_grid.addWidget(QLabel("LGA Col:"), 1, 0)
        map_grid.addWidget(self.cmb_col_lga, 1, 1)
        map_grid.addWidget(QLabel("Ward Col:"), 1, 2)
        map_grid.addWidget(self.cmb_col_ward, 1, 3)
        map_grid.addWidget(QLabel("DB Scope:"), 1, 4)
        map_grid.addWidget(self.cmb_scope_lga, 1, 5)
        cfg_lay.addLayout(map_grid)

        # Row 3: Options & Run/Download buttons
        act_row = QHBoxLayout()
        act_row.setSpacing(10)

        self.chk_fuzzy = QCheckBox("Include Possible / Close Name Matches (separate Review sheet)")
        self.chk_fuzzy.setChecked(True)

        self.btn_run = QPushButton("Run Matching")
        self.btn_run.setProperty("class", "primary")
        self.btn_run.setMinimumHeight(36)
        self.btn_run.setEnabled(False)
        self.btn_run.clicked.connect(self._run_matching)

        self.btn_export = QPushButton("Save / Download Matched Excel (.xlsx)")
        self.btn_export.setProperty("class", "secondary")
        self.btn_export.setMinimumHeight(36)
        self.btn_export.setEnabled(False)
        self.btn_export.clicked.connect(self._export_excel)

        act_row.addWidget(self.chk_fuzzy, 1)
        act_row.addWidget(self.btn_run)
        act_row.addWidget(self.btn_export)
        cfg_lay.addLayout(act_row)

        # Progress bar
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet("color: #0B5D3B; font-size: 12px; font-weight: 500;")
        self.lbl_status.setVisible(False)
        cfg_lay.addWidget(self.progress_bar)
        cfg_lay.addWidget(self.lbl_status)

        root.addWidget(cfg_card)

        # 4 Summary KPI Cards
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(12)
        self.card_total = StatCard("Uploaded Rows", "0", "Rows in selected file(s)", "#2563EB")
        self.card_matched = StatCard("Confirmed Matched", "0", "Matched with APC Member ID", "#059669")
        self.card_possible = StatCard("Possible (Review)", "0", "Close name / ambiguous matches", "#D97706")
        self.card_unmatched = StatCard("Unmatched", "0", "Not found in APC DB", "#DC2626")
        for c in (self.card_total, self.card_matched, self.card_possible, self.card_unmatched):
            kpi_row.addWidget(c, 1)
        root.addLayout(kpi_row)

        # Results + Downloadable History Tabs
        self.tabs = QTabWidget()
        self.tbl_matched = self._make_result_table(include_apc=True)
        self.tbl_possible = self._make_result_table(include_apc=True)
        self.tbl_unmatched = self._make_result_table(include_apc=False)
        self.history_tab = self._build_history_tab()

        self.tabs.addTab(self.tbl_matched, "Matched Members (0)")
        self.tabs.addTab(self.tbl_possible, "Possible Matches — Review (0)")
        self.tabs.addTab(self.tbl_unmatched, "Unmatched Members (0)")
        self.tabs.addTab(self.history_tab, "Matching History (0)")
        root.addWidget(self.tabs, 1)

    def _build_history_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(10)

        self.tbl_history = QTableWidget(0, 9)
        self.tbl_history.setHorizontalHeaderLabels(
            [
                "Date",
                "Source File(s)",
                "Scope",
                "Uploaded",
                "Matched",
                "Possible",
                "Unmatched",
                "Match %",
                "Saved Report Path",
            ]
        )
        self.tbl_history.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl_history.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_history.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_history.verticalHeader().setVisible(False)
        lay.addWidget(self.tbl_history, 1)

        h_btns = QHBoxLayout()
        btn_dl = QPushButton("Download / Save Selected Report...")
        btn_dl.setProperty("class", "primary")
        btn_dl.clicked.connect(self._download_selected_history)

        btn_open = QPushButton("Open Containing Folder")
        btn_open.setProperty("class", "secondary")
        btn_open.clicked.connect(self._open_selected_history_folder)

        btn_del = QPushButton("Delete Entry")
        btn_del.setProperty("class", "danger")
        btn_del.clicked.connect(self._delete_selected_history)

        btn_ref = QPushButton("Refresh History")
        btn_ref.setProperty("class", "secondary")
        btn_ref.clicked.connect(self.refresh)

        h_btns.addWidget(btn_dl)
        h_btns.addWidget(btn_open)
        h_btns.addWidget(btn_del)
        h_btns.addWidget(btn_ref)
        h_btns.addStretch()
        lay.addLayout(h_btns)
        return w

    def refresh(self) -> None:
        """Reload persistent Matching History table and scan DATA MATCHING for available LGAs."""
        self._refresh_discovered_lgas()
        self._history_entries = self.db.list_match_history(limit=200)
        self.tabs.setTabText(3, f"Matching History ({len(self._history_entries)})")
        self.tbl_history.setRowCount(len(self._history_entries))
        for r, entry in enumerate(self._history_entries):
            vals = [
                str(entry["created_at"])[:19].replace("T", " "),
                str(entry["source_files"]),
                str(entry["scope_lga"]),
                f"{int(entry['total_uploaded']):,}",
                f"{int(entry['matched_count']):,}",
                f"{int(entry['possible_count']):,}",
                f"{int(entry['unmatched_count']):,}",
                f"{float(entry['match_rate']):.1f}%",
                str(entry["report_path"]),
            ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
                self.tbl_history.setItem(r, c, it)

    @staticmethod
    def _make_result_table(include_apc: bool) -> QTableWidget:
        cols = (
            [
                "Row #",
                "Uploaded Name",
                "Uploaded Phone",
                "Uploaded Ward",
                "APC Member ID",
                "APC Full Name",
                "APC DOB",
                "APC Phone",
                "APC Alt Phone",
                "APC Email",
                "APC Occupation",
                "APC Ward",
                "Match Type",
                "Confidence",
            ]
            if include_apc
            else [
                "Row #",
                "Uploaded Name",
                "Uploaded Phone",
                "Uploaded Account",
                "Uploaded LGA",
                "Uploaded Ward",
                "Status",
            ]
        )
        tbl = QTableWidget(0, len(cols))
        tbl.setHorizontalHeaderLabels(cols)
        tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        tbl.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        tbl.verticalHeader().setVisible(False)
        return tbl

    def _browse_files(self, append: bool = False) -> None:
        start_dir = str(Path.cwd() / "DATA MATCHING") if (Path.cwd() / "DATA MATCHING").is_dir() else str(Path.home())
        file_strs, _ = QFileDialog.getOpenFileNames(
            self,
            "Select One or Multiple LGA Member Data Files to Match",
            start_dir,
            "Spreadsheets (*.xlsx *.csv);;All Files (*)",
        )
        if not file_strs:
            return
        new_paths = [Path(f) for f in file_strs]
        if append:
            existing_set = {p.resolve() for p in self._file_paths}
            for p in new_paths:
                if p.resolve() not in existing_set:
                    self._file_paths.append(p)
                    existing_set.add(p.resolve())
        else:
            self._file_paths = new_paths

        self._update_selected_files_ui()

    def _clear_files(self) -> None:
        self._file_paths = []
        self._headers_by_sheet = {}
        self.ed_file_path.clear()
        self.ed_file_path.setToolTip("")
        self.cmb_sheet.clear()
        self.btn_run.setEnabled(False)

    def _update_selected_files_ui(self) -> None:
        if not self._file_paths:
            self._clear_files()
            return

        if len(self._file_paths) == 1:
            path = self._file_paths[0]
            try:
                sheets, headers_by_sheet = inspect_spreadsheet(path)
            except Exception as exc:
                QMessageBox.critical(self, "Read Error", f"Could not read spreadsheet:\n{exc}")
                return
            self._headers_by_sheet = headers_by_sheet
            self.ed_file_path.setText(str(path))
            self.ed_file_path.setToolTip(str(path))
            self.cmb_sheet.setEnabled(True)
            self.cmb_sheet.blockSignals(True)
            self.cmb_sheet.clear()
            for s in sheets:
                self.cmb_sheet.addItem(s)
            self.cmb_sheet.blockSignals(False)
            for cmb in (self.cmb_col_name, self.cmb_col_phone, self.cmb_col_acct, self.cmb_col_lga, self.cmb_col_ward):
                cmb.setEnabled(True)
            if sheets:
                self._on_sheet_changed(sheets[0])
        else:
            names = [p.name for p in self._file_paths]
            preview = ", ".join(names[:4]) + (f" +{len(names) - 4} more" if len(names) > 4 else "")
            self.ed_file_path.setText(f"{len(names)} LGA files selected: {preview}")
            self.ed_file_path.setToolTip("\n".join(str(p) for p in self._file_paths))
            self.cmb_sheet.blockSignals(True)
            self.cmb_sheet.clear()
            self.cmb_sheet.addItem("Auto (1st sheet per file)")
            self.cmb_sheet.setEnabled(False)
            self.cmb_sheet.blockSignals(False)
            for cmb in (self.cmb_col_name, self.cmb_col_phone, self.cmb_col_acct, self.cmb_col_lga, self.cmb_col_ward):
                cmb.clear()
                cmb.addItem("Auto-detect per file", "")
                cmb.setEnabled(False)
            # Multi-LGA batch should match against All Extracted LGAs by default
            self.cmb_scope_lga.setCurrentIndex(0)

        self.btn_run.setEnabled(True)

    def _populate_col_combo(self, combo: QComboBox, headers: list[str], selected: Optional[str]) -> None:
        combo.clear()
        combo.addItem("— None —", "")
        for h in headers:
            if h:
                combo.addItem(h, h)
        if selected:
            idx = combo.findData(selected)
            if idx >= 0:
                combo.setCurrentIndex(idx)

    def _on_sheet_changed(self, sheet_name: str) -> None:
        if len(self._file_paths) != 1:
            return
        headers = self._headers_by_sheet.get(sheet_name, [])
        detected = auto_detect_columns(headers)
        self._populate_col_combo(self.cmb_col_name, headers, detected.name_col)
        self._populate_col_combo(self.cmb_col_phone, headers, detected.phone_col)
        self._populate_col_combo(self.cmb_col_acct, headers, detected.account_col)
        self._populate_col_combo(self.cmb_col_lga, headers, detected.lga_col)
        self._populate_col_combo(self.cmb_col_ward, headers, detected.ward_col)

        idx = self.cmb_scope_lga.findData(sheet_name.strip().upper())
        if idx >= 0:
            self.cmb_scope_lga.setCurrentIndex(idx)
        else:
            self.cmb_scope_lga.setCurrentIndex(0)

    def _current_mapping(self) -> Optional[ColumnMapping]:
        if len(self._file_paths) > 1:
            return None
        return ColumnMapping(
            name_col=self.cmb_col_name.currentData() or None,
            phone_col=self.cmb_col_phone.currentData() or None,
            account_col=self.cmb_col_acct.currentData() or None,
            lga_col=self.cmb_col_lga.currentData() or None,
            ward_col=self.cmb_col_ward.currentData() or None,
        )

    def _refresh_discovered_lgas(self) -> None:
        search_dirs = [
            Path.cwd() / "DATA MATCHING",
            self._exports_root() / "Data_Matching_Reports",
        ]
        prev = self.cmb_ready_lga.currentData() or ""
        self._discovered_lga_files = discover_matched_lga_files(search_dirs)
        self.cmb_ready_lga.blockSignals(True)
        self.cmb_ready_lga.clear()
        if not self._discovered_lga_files:
            self.cmb_ready_lga.addItem("No matched LGA files found in DATA MATCHING/", "")
        else:
            for lga, p in sorted(self._discovered_lga_files.items()):
                self.cmb_ready_lga.addItem(f"{lga}  ({p.name})", lga)
            if prev:
                idx = self.cmb_ready_lga.findData(prev)
                if idx >= 0:
                    self.cmb_ready_lga.setCurrentIndex(idx)
        self.cmb_ready_lga.blockSignals(False)
        has_any = bool(self._discovered_lga_files)
        self.btn_dl_lga.setEnabled(has_any)
        self.btn_dl_all_lgas.setEnabled(has_any)

    def _download_selected_formatted_lga(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        lga = self.cmb_ready_lga.currentData()
        if not lga or lga not in self._discovered_lga_files:
            QMessageBox.information(self, "No LGA Selected", "Select an LGA from the dropdown first.")
            return
        max_pu = self.spn_max_pu.value()
        default_name = f"{lga.replace(' ', '_')}_APC_Matched_Complete_and_Max{max_pu}.xlsx"
        dest_str, _ = QFileDialog.getSaveFileName(
            self,
            f"Save Formatted {lga} Matches",
            str(Path.home() / "Downloads" / default_name),
            "Excel Workbooks (*.xlsx)",
        )
        if not dest_str:
            return
        self._set_busy(True, f"0% — Formatting {lga} (Complete + Max {max_pu}/PU)...")
        self._worker = _FormattedLgaExportWorker(
            db=self.db,
            mode="SINGLE",
            lga_files=self._discovered_lga_files,
            dest_path=Path(dest_str),
            max_per_pu=max_pu,
            selected_lga=lga,
        )
        self._worker.progress_changed.connect(self._on_progress)
        self._worker.finished_ok.connect(self._on_formatted_export_finished)
        self._worker.failed.connect(self._on_worker_error)
        self._worker.start()

    def _download_all_formatted_lgas_zip(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        if not self._discovered_lga_files:
            return
        max_pu = self.spn_max_pu.value()
        default_name = f"All_{len(self._discovered_lga_files)}_LGAs_APC_Matched_Complete_and_Max{max_pu}.zip"
        dest_str, _ = QFileDialog.getSaveFileName(
            self,
            "Save All Formatted LGA Matches (.zip)",
            str(Path.home() / "Downloads" / default_name),
            "ZIP Archives (*.zip)",
        )
        if not dest_str:
            return
        self._set_busy(True, f"0% — Formatting all {len(self._discovered_lga_files)} LGAs...")
        self._worker = _FormattedLgaExportWorker(
            db=self.db,
            mode="ALL_ZIP",
            lga_files=self._discovered_lga_files,
            dest_path=Path(dest_str),
            max_per_pu=max_pu,
            staging_dir=self._exports_root() / "Data_Matching_Formatted",
        )
        self._worker.progress_changed.connect(self._on_progress)
        self._worker.finished_ok.connect(self._on_formatted_export_finished)
        self._worker.failed.connect(self._on_worker_error)
        self._worker.start()

    def _on_formatted_export_finished(self, message: str) -> None:
        self._set_busy(False, "Formatted LGA download complete.")
        QMessageBox.information(self, "Download Complete", message)

    def _set_busy(self, busy: bool, status: str = "") -> None:
        self.btn_upload.setEnabled(not busy)
        self.btn_add_files.setEnabled(not busy)
        self.btn_clear_files.setEnabled(not busy)
        self.btn_run.setEnabled(not busy and bool(self._file_paths))
        self.btn_export.setEnabled(not busy and self._last_report is not None)
        self.btn_dl_lga.setEnabled(not busy and bool(self._discovered_lga_files))
        self.btn_dl_all_lgas.setEnabled(not busy and bool(self._discovered_lga_files))
        self.btn_refresh_lgas.setEnabled(not busy)
        self.progress_bar.setVisible(busy)
        self.lbl_status.setVisible(busy or bool(status))
        self.lbl_status.setText(status)

    def _run_matching(self) -> None:
        if not self._file_paths:
            QMessageBox.warning(self, "No Files", "Please upload at least one Excel or CSV file first.")
            return
        if self._worker and self._worker.isRunning():
            return
        mapping = self._current_mapping()
        if mapping is not None and not (mapping.name_col or mapping.phone_col or mapping.account_col):
            QMessageBox.warning(
                self,
                "Column Mapping Needed",
                "Select at least one column to match on (Name, Phone, or Account Number).",
            )
            return

        self._set_busy(True, f"0% — Matching {len(self._file_paths)} file(s)...")
        self.progress_bar.setValue(0)
        sheet_override = self.cmb_sheet.currentText() if len(self._file_paths) == 1 else None
        self._worker = _MatchWorker(
            db=self.db,
            exports_root=self._exports_root(),
            file_paths=self._file_paths,
            sheet_name=sheet_override,
            mapping=mapping,
            scope_lga=self.cmb_scope_lga.currentData() or None,
            include_fuzzy=self.chk_fuzzy.isChecked(),
        )
        self._worker.progress_changed.connect(self._on_progress)
        self._worker.finished_ok.connect(self._on_match_finished)
        self._worker.failed.connect(self._on_worker_error)
        self._worker.start()

    def _on_progress(self, pct: int, msg: str) -> None:
        self.progress_bar.setValue(max(0, min(100, pct)))
        self.lbl_status.setText(f"{pct}% — {msg}")

    def _on_match_finished(self, report: MatchReport, auto_saved_path: str) -> None:
        self._last_report = report
        self._last_auto_saved_path = Path(auto_saved_path)
        tot = report.total_uploaded
        m_cnt = len(report.matched)
        p_cnt = len(report.possible)
        u_cnt = len(report.unmatched)
        pct = (m_cnt / max(1, tot)) * 100.0

        self.card_total.set_value(tot)
        self.card_matched.set_value(m_cnt)
        self.card_possible.set_value(p_cnt)
        self.card_unmatched.set_value(u_cnt)

        self.tabs.setTabText(0, f"Matched Members ({m_cnt:,})")
        self.tabs.setTabText(1, f"Possible Matches — Review ({p_cnt:,})")
        self.tabs.setTabText(2, f"Unmatched Members ({u_cnt:,})")

        mapping = self._current_mapping() or auto_detect_columns(report.source_headers)
        self._fill_table(self.tbl_matched, report.matched, mapping, include_apc=True)
        self._fill_table(self.tbl_possible, report.possible, mapping, include_apc=True)
        self._fill_table(self.tbl_unmatched, report.unmatched, mapping, include_apc=False)
        self.refresh()

        self._set_busy(
            False,
            f"Complete: {m_cnt:,} / {tot:,} confirmed matched ({pct:.1f}%), "
            f"{p_cnt:,} possible, {u_cnt:,} unmatched. Auto-saved to Matching History!",
        )

    def _fill_table(
        self,
        tbl: QTableWidget,
        items: list[MatchRowResult],
        mapping: ColumnMapping,
        include_apc: bool,
    ) -> None:
        preview = items[: self.MAX_PREVIEW_ROWS]
        tbl.setRowCount(len(preview))
        for r, item in enumerate(preview):
            sd = item.source_data
            name_v = str(sd.get(mapping.name_col, "") or "") if mapping.name_col else ""
            phone_v = str(sd.get(mapping.phone_col, "") or "") if mapping.phone_col else ""
            acct_v = str(sd.get(mapping.account_col, "") or "") if mapping.account_col else ""
            lga_v = str(sd.get(mapping.lga_col, "") or "") if mapping.lga_col else ""
            ward_v = str(sd.get(mapping.ward_col, "") or "") if mapping.ward_col else ""
            if include_apc:
                m = item.matched_member
                vals = [
                    str(item.row_index),
                    name_v,
                    phone_v,
                    ward_v,
                    m.member_id if m else "",
                    m.full_name if m else "",
                    m.date_of_birth if m else "",
                    m.phone if m else "",
                    m.alt_phone if m else "",
                    m.email if m else "",
                    m.occupation if m else "",
                    m.ward if m else "",
                    item.match_type,
                    item.confidence,
                ]
            else:
                vals = [
                    str(item.row_index),
                    name_v,
                    phone_v,
                    acct_v,
                    lga_v,
                    ward_v,
                    "Unmatched",
                ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
                tbl.setItem(r, c, it)

    def _export_excel(self) -> None:
        if not self._last_report:
            return
        if self._worker and self._worker.isRunning():
            return
        if self._last_auto_saved_path and self._last_auto_saved_path.exists():
            default_name = self._last_auto_saved_path.name
            default_dir = str(Path.home() / "Downloads" / default_name)
            dest_str, _ = QFileDialog.getSaveFileName(
                self, "Save Matched Excel Report", default_dir, "Excel Workbooks (*.xlsx)"
            )
            if dest_str:
                shutil.copy2(self._last_auto_saved_path, dest_str)
                QMessageBox.information(self, "Download Complete", f"Saved matched Excel report to:\n{dest_str}")
            return

        default_name = (
            f"{self._file_paths[0].stem}_APC_Matched_Report.xlsx"
            if len(self._file_paths) == 1
            else "MultiLGA_APC_Matched_Report.xlsx"
        )
        dest_str, _ = QFileDialog.getSaveFileName(
            self,
            "Save Matched Excel Report",
            str(Path.home() / "Downloads" / default_name),
            "Excel Workbooks (*.xlsx)",
        )
        if not dest_str:
            return
        self._set_busy(True, "0% — Exporting matched Excel workbook...")
        self._worker = _ExportMatchWorker(self.db, self._last_report, Path(dest_str))
        self._worker.progress_changed.connect(self._on_progress)
        self._worker.finished_ok.connect(self._on_export_finished)
        self._worker.failed.connect(self._on_worker_error)
        self._worker.start()

    def _selected_history_entry(self) -> Optional[dict]:
        rows = self.tbl_history.selectionModel().selectedRows()
        if not rows:
            QMessageBox.information(self, "No Row Selected", "Select a match history row first.")
            return None
        row_idx = rows[0].row()
        if 0 <= row_idx < len(self._history_entries):
            return self._history_entries[row_idx]
        return None

    def _download_selected_history(self) -> None:
        entry = self._selected_history_entry()
        if not entry:
            return
        src = Path(entry["report_path"])
        if not src.exists():
            QMessageBox.warning(self, "File Missing", f"Saved report file not found at:\n{src}")
            return
        default_dest = str(Path.home() / "Downloads" / src.name)
        dest, _ = QFileDialog.getSaveFileName(
            self, "Save Match History Report As", default_dest, "Excel Workbooks (*.xlsx)"
        )
        if dest:
            shutil.copy2(src, dest)
            QMessageBox.information(self, "Download Complete", f"Saved report to:\n{dest}")

    def _open_selected_history_folder(self) -> None:
        entry = self._selected_history_entry()
        if not entry:
            return
        src = Path(entry["report_path"])
        folder = src.parent if src.parent.exists() else self._exports_root()
        os.startfile(str(folder))

    def _delete_selected_history(self) -> None:
        entry = self._selected_history_entry()
        if not entry:
            return
        reply = QMessageBox.question(
            self,
            "Delete Match History",
            f"Remove '{entry['source_files']}' from Matching History?",
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.db.delete_match_history(int(entry["id"]))
            self.refresh()

    def _on_export_finished(self, saved_path: str) -> None:
        self._set_busy(False, f"Saved matched report to: {saved_path}")
        QMessageBox.information(
            self,
            "Export Complete",
            f"Matched Excel Report saved to:\n{saved_path}",
        )

    def _on_worker_error(self, err: str) -> None:
        self._set_busy(False, f"Error: {err}")
        QMessageBox.critical(self, "Matching Error", err)
