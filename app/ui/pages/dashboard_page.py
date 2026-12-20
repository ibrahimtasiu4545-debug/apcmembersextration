"""Enterprise Dashboard page with live DB-backed statistics and New Extraction CTA."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.storage.database import DatabaseManager
from app.ui.widgets.stat_card import StatCard


class DashboardPage(QWidget):
    """Main landing dashboard displaying live extraction KPIs and recent jobs."""

    new_extraction_requested = Signal()
    open_portal_config_requested = Signal()

    def __init__(self, db: DatabaseManager) -> None:
        super().__init__()
        self.db = db
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(20)

        # Top Header + Prominent CTA
        header = QHBoxLayout()
        title_col = QVBoxLayout()
        title = QLabel("Operations Dashboard")
        title.setProperty("class", "page-title")
        subtitle = QLabel(
            "Real-time overview of authorized APC membership extractions, geographical coverage, and reports."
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

        # 8 KPI Cards Grid (2x4)
        grid = QGridLayout()
        grid.setSpacing(14)

        self.card_extracted = StatCard("Records Extracted", "0", "Unique verified Member IDs", "#0B5D3B")
        self.card_processed = StatCard("Total Processed", "0", "Listing rows discovered", "#0F766E")
        self.card_lgas = StatCard("LGAs Covered", "0", "Authorized Katsina LGAs", "#2563EB")
        self.card_wards = StatCard("Wards Processed", "0", "Distinct wards extracted", "#7C3AED")
        self.card_completed = StatCard("Completed Jobs", "0", "Finished extraction runs", "#059669")
        self.card_failed = StatCard("Failed Records", "0", "Unresolved item errors", "#DC2626")
        self.card_pending = StatCard("Pending / Active Jobs", "0", "Queued, running, or paused", "#D97706")
        self.card_reports = StatCard("Available Reports", "0", "JSON, Excel & Word files", "#475569")

        cards = [
            self.card_extracted,
            self.card_processed,
            self.card_lgas,
            self.card_wards,
            self.card_completed,
            self.card_failed,
            self.card_pending,
            self.card_reports,
        ]
        for idx, card in enumerate(cards):
            grid.addWidget(card, idx // 4, idx % 4)
        root.addLayout(grid)

        # Split bottom: Recent Extraction Jobs + 34-LGA Coverage Matrix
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

        self.jobs_table = QTableWidget(0, 6)
        self.jobs_table.setHorizontalHeaderLabels(
            ["Job ID", "Job Name", "Status", "Saved", "Failed", "Created At"]
        )
        self.jobs_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.jobs_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.jobs_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.jobs_table.verticalHeader().setVisible(False)
        recent_layout.addWidget(self.jobs_table, 1)
        bottom_split.addWidget(recent_card, 1)

        # 34-LGA Coverage Card
        cov_card = QFrame()
        cov_card.setProperty("class", "card")
        cov_layout = QVBoxLayout(cov_card)
        cov_layout.setContentsMargins(16, 16, 16, 16)
        cov_layout.setSpacing(10)

        self.lbl_cov_summary = QLabel("34-LGA Coverage: 0 Completed | 0 Partial | 34 Pending")
        self.lbl_cov_summary.setProperty("class", "section-title")
        cov_layout.addWidget(self.lbl_cov_summary)

        self.cov_table = QTableWidget(0, 6)
        self.cov_table.setHorizontalHeaderLabels(
            ["LGA", "Status", "Wards", "Polling Units", "Members", "Errors"]
        )
        self.cov_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.cov_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.cov_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.cov_table.verticalHeader().setVisible(False)
        cov_layout.addWidget(self.cov_table, 1)
        bottom_split.addWidget(cov_card, 1)

        root.addLayout(bottom_split, 1)
        self.refresh()

    def refresh(self) -> None:
        stats = self.db.get_dashboard_stats()
        self.card_extracted.set_value(stats["records_extracted"])
        self.card_processed.set_value(stats["total_processed"])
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
                f"{job.failed_records_count:,}",
                job.created_at[:19].replace("T", " "),
            ]
            for c, val in enumerate(vals):
                item = QTableWidgetItem(val)
                item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
                self.jobs_table.setItem(r, c, item)

        coverage = self.db.get_lga_coverage_summary()
        comp_cnt = sum(1 for x in coverage if x["status"] == "COMPLETED")
        part_cnt = sum(1 for x in coverage if x["status"] == "PARTIAL / IN_PROGRESS")
        pend_cnt = sum(1 for x in coverage if x["status"] == "PENDING")
        self.lbl_cov_summary.setText(
            f"34-LGA Coverage: {comp_cnt} Completed | {part_cnt} Partial | {pend_cnt} Pending"
        )
        self.cov_table.setRowCount(len(coverage))
        for r, item in enumerate(coverage):
            vals = [
                item["lga"],
                item["status"],
                str(item["wards"]),
                str(item["polling_units"]),
                f"{item['unique_members']:,}",
                str(item["unresolved_errors"]),
            ]
            for c, val in enumerate(vals):
                self.cov_table.setItem(r, c, QTableWidgetItem(val))
