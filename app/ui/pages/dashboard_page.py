"""Enterprise Dashboard page with live DB-backed statistics and New Extraction CTA."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.storage.database import DatabaseManager
from app.ui.widgets.stat_card import StatCard


class DashboardPage(QWidget):
    """Main landing dashboard displaying live extraction KPIs, duplicates, and LGA site parity."""

    new_extraction_requested = Signal()
    open_portal_config_requested = Signal()
    verify_site_totals_requested = Signal(list)  # list[str] of LGAs
    resolve_missing_requested = Signal(list)  # list[str] of LGAs

    def __init__(self, db: DatabaseManager) -> None:
        super().__init__()
        self.db = db
        self._last_coverage: list[dict] = []
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(18)

        # Top Header + Prominent CTA
        header = QHBoxLayout()
        title_col = QVBoxLayout()
        title = QLabel("Operations Dashboard & Summary")
        title.setProperty("class", "page-title")
        subtitle = QLabel(
            "Real-time overview of APC membership extractions, duplicates detected, error resolution, and LGA site parity."
        )
        subtitle.setProperty("class", "page-subtitle")
        title_col.addWidget(title)
        title_col.addWidget(subtitle)
        header.addLayout(title_col, 1)

        btn_portal = QPushButton("Portal Config")
        btn_portal.setProperty("class", "secondary")
        btn_portal.clicked.connect(self.open_portal_config_requested.emit)
        header.addWidget(btn_portal)

        btn_new = QPushButton("+ New Extraction")
        btn_new.setProperty("class", "primary")
        btn_new.setMinimumHeight(40)
        btn_new.clicked.connect(self.new_extraction_requested.emit)
        header.addWidget(btn_new)
        root.addLayout(header)

        # 9 KPI Cards Grid (3x3) including Duplicates Found
        grid = QGridLayout()
        grid.setSpacing(12)

        self.card_extracted = StatCard("Records Extracted", "0", "Unique verified Member IDs", "#0B5D3B")
        self.card_processed = StatCard("Total Processed", "0", "Listing rows discovered", "#0F766E")
        self.card_duplicates = StatCard("Duplicates Found", "0", "Duplicate Member IDs detected", "#B45309")
        self.card_lgas = StatCard("LGAs Covered", "0", "Authorized Katsina LGAs", "#2563EB")
        self.card_wards = StatCard("Wards Processed", "0", "Distinct wards extracted", "#7C3AED")
        self.card_completed = StatCard("Completed Jobs", "0", "Finished extraction runs", "#059669")
        self.card_failed = StatCard("Failed Records", "0", "Unresolved item errors", "#DC2626")
        self.card_pending = StatCard("Pending / Active Jobs", "0", "Queued, running, or paused", "#D97706")
        self.card_reports = StatCard("Available Reports", "0", "JSON, Excel & Word files", "#475569")

        cards = [
            self.card_extracted,
            self.card_processed,
            self.card_duplicates,
            self.card_lgas,
            self.card_wards,
            self.card_completed,
            self.card_failed,
            self.card_pending,
            self.card_reports,
        ]
        for idx, card in enumerate(cards):
            grid.addWidget(card, idx // 3, idx % 3)
        root.addLayout(grid)

        # Split bottom: Recent Extraction Jobs + 34-LGA Coverage & Site Parity Matrix
        bottom_split = QHBoxLayout()

        recent_card = QFrame()
        recent_card.setProperty("class", "card")
        recent_layout = QVBoxLayout(recent_card)
        recent_layout.setContentsMargins(16, 16, 16, 16)
        recent_layout.setSpacing(10)

        sec_hdr = QHBoxLayout()
        sec_title = QLabel("Recent Extraction Jobs")
        sec_title.setProperty("class", "section-title")
        sec_hdr.addWidget(sec_title)
        sec_hdr.addStretch()
        btn_refresh = QPushButton("Refresh")
        btn_refresh.setProperty("class", "secondary")
        btn_refresh.clicked.connect(self.refresh)
        sec_hdr.addWidget(btn_refresh)
        recent_layout.addLayout(sec_hdr)

        self.jobs_table = QTableWidget(0, 7)
        self.jobs_table.setHorizontalHeaderLabels(
            ["Job ID", "Job Name", "Status", "Saved", "Dups", "Failed", "Created At"]
        )
        self.jobs_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.jobs_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.jobs_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.jobs_table.verticalHeader().setVisible(False)
        recent_layout.addWidget(self.jobs_table, 1)
        bottom_split.addWidget(recent_card, 4)

        # 34-LGA Coverage & Site Parity Card
        cov_card = QFrame()
        cov_card.setProperty("class", "card")
        cov_layout = QVBoxLayout(cov_card)
        cov_layout.setContentsMargins(16, 16, 16, 16)
        cov_layout.setSpacing(10)

        cov_hdr = QHBoxLayout()
        self.lbl_cov_summary = QLabel("34-LGA Parity: 0 Match | 0 Errors | 0 Partial | 34 Pending")
        self.lbl_cov_summary.setProperty("class", "section-title")
        cov_hdr.addWidget(self.lbl_cov_summary, 1)

        btn_verify = QPushButton("Verify Site Totals")
        btn_verify.setProperty("class", "secondary")
        btn_verify.setToolTip("Select LGA(s) in the table to verify their exact site figures")
        btn_verify.clicked.connect(self._on_verify_site_totals)

        btn_resolve = QPushButton("Resolve Errors && Missing")
        btn_resolve.setProperty("class", "primary")
        btn_resolve.setToolTip(
            "Select an LGA in the table (or pick one) to resolve its errors and extract missing records"
        )
        btn_resolve.clicked.connect(self._on_resolve_missing)

        cov_hdr.addWidget(btn_verify)
        cov_hdr.addWidget(btn_resolve)
        cov_layout.addLayout(cov_hdr)

        cov_hint = QLabel("Select an LGA row below to verify or resolve that specific LGA's errors and missing records.")
        cov_hint.setStyleSheet("color: #64748B; font-size: 11px;")
        cov_layout.addWidget(cov_hint)

        self.cov_table = QTableWidget(0, 7)
        self.cov_table.setHorizontalHeaderLabels(
            ["LGA", "Status", "Site Total", "Extracted", "Duplicates", "Missing", "Errors"]
        )
        self.cov_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.cov_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.cov_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.cov_table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.cov_table.verticalHeader().setVisible(False)
        cov_layout.addWidget(self.cov_table, 1)
        bottom_split.addWidget(cov_card, 6)

        root.addLayout(bottom_split, 1)
        self.refresh()

    def _selected_lgas_from_table(self) -> list[str]:
        rows = sorted({idx.row() for idx in self.cov_table.selectionModel().selectedRows()})
        return [
            self.cov_table.item(r, 0).text()
            for r in rows
            if self.cov_table.item(r, 0) is not None
        ]

    def _on_verify_site_totals(self) -> None:
        selected = self._selected_lgas_from_table()
        if not selected:
            candidates = [x for x in self._last_coverage if x["unique_members"] > 0]
            if not candidates:
                QMessageBox.information(
                    self,
                    "Select an LGA",
                    "Please select an LGA row in the table first to verify its site total.",
                )
                return
            labels = [
                f"{x['lga']}  (Extracted: {x['unique_members']:,}, Errors: {x['unresolved_errors']})"
                for x in candidates
            ]
            choice, ok = QInputDialog.getItem(
                self,
                "Select LGA to Verify",
                "Choose the LGA to verify against the portal:",
                labels,
                0,
                False,
            )
            if not ok or not choice:
                return
            selected = [choice.split("  (")[0].strip()]
        self.verify_site_totals_requested.emit(selected)

    def _on_resolve_missing(self) -> None:
        selected = self._selected_lgas_from_table()
        if not selected:
            candidates = [
                x
                for x in self._last_coverage
                if x["unresolved_errors"] > 0
                or (x["missing_count"] is not None and x["missing_count"] > 0)
                or x["status"] in ("HAS ERRORS", "MISSING RECORDS", "PARTIAL / IN_PROGRESS")
            ]
            if not candidates:
                QMessageBox.information(
                    self,
                    "Select an LGA",
                    "No LGAs currently have errors or missing records. Click an LGA row in the table if you want to check it.",
                )
                return
            labels = []
            for x in candidates:
                miss_part = f", Missing: {x['missing_count']:,}" if x["missing_count"] is not None else ""
                labels.append(
                    f"{x['lga']}  (Errors: {x['unresolved_errors']}{miss_part}, Extracted: {x['unique_members']:,})"
                )
            choice, ok = QInputDialog.getItem(
                self,
                "Select LGA to Resolve",
                "Select ONE LGA to resolve its errors and extract missing records:",
                labels,
                0,
                False,
            )
            if not ok or not choice:
                return
            selected = [choice.split("  (")[0].strip()]
        self.resolve_missing_requested.emit(selected)

    def refresh(self) -> None:
        stats = self.db.get_dashboard_stats()
        self.card_extracted.set_value(stats["records_extracted"])
        self.card_processed.set_value(stats["total_processed"])
        self.card_duplicates.set_value(stats.get("duplicates_detected", 0))
        self.card_lgas.set_value(stats["lgas_covered"])
        self.card_wards.set_value(stats["wards_processed"])
        self.card_completed.set_value(stats["completed_jobs"])
        self.card_failed.set_value(stats["failed_records"])
        self.card_pending.set_value(stats["pending_jobs"])
        self.card_reports.set_value(stats["available_reports"])

        jobs = self.db.list_jobs(limit=15)
        self.jobs_table.setRowCount(len(jobs))
        for r, job in enumerate(jobs):
            vals = [
                job.job_id,
                job.config.job_name,
                job.status.value,
                f"{job.records_saved:,}",
                f"{job.duplicates_detected:,}",
                f"{job.failed_records_count:,}",
                job.created_at[:19].replace("T", " "),
            ]
            for c, val in enumerate(vals):
                item = QTableWidgetItem(val)
                item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
                self.jobs_table.setItem(r, c, item)

        coverage = self.db.get_lga_coverage_summary()
        self._last_coverage = coverage
        match_cnt = sum(1 for x in coverage if x["status"] in ("EXACT MATCH", "COMPLETED"))
        err_cnt = sum(1 for x in coverage if x["status"] == "HAS ERRORS")
        miss_cnt = sum(1 for x in coverage if x["status"] in ("MISSING RECORDS", "PARTIAL / IN_PROGRESS"))
        pend_cnt = sum(1 for x in coverage if x["status"] == "PENDING")
        self.lbl_cov_summary.setText(
            f"34-LGA Parity: {match_cnt} Complete/Match | {err_cnt} Errors | {miss_cnt} Partial/Missing | {pend_cnt} Pending"
        )
        self.cov_table.setRowCount(len(coverage))
        for r, item in enumerate(coverage):
            site_str = f"{item['site_total']:,}" if item["site_total"] is not None else "—"
            miss_str = f"{item['missing_count']:,}" if item["missing_count"] is not None else "—"
            vals = [
                item["lga"],
                item["status"],
                site_str,
                f"{item['unique_members']:,}",
                f"{item['duplicates']:,}",
                miss_str,
                str(item["unresolved_errors"]),
            ]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c == 1:
                    if val == "EXACT MATCH":
                        cell.setForeground(QColor("#059669"))
                    elif val == "HAS ERRORS":
                        cell.setForeground(QColor("#DC2626"))
                    elif val == "MISSING RECORDS":
                        cell.setForeground(QColor("#D97706"))
                elif c == 6 and item["unresolved_errors"] > 0:
                    cell.setForeground(QColor("#DC2626"))
                elif c == 4 and item["duplicates"] > 0:
                    cell.setForeground(QColor("#B45309"))
                self.cov_table.setItem(r, c, cell)
