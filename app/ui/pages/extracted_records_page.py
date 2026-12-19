"""Extracted Records browser and Member Detail / Photo preview page."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.config.constants import KATSINA_LGAS
from app.models.member import MemberRecord
from app.storage.database import DatabaseManager


class ExtractedRecordsPage(QWidget):
    """Search, filter, and inspect extracted member records and their photographs."""

    def __init__(self, db: DatabaseManager) -> None:
        super().__init__()
        self.db = db
        self._records: list[MemberRecord] = []
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(16)

        title = QLabel("Extracted Member Records")
        title.setProperty("class", "page-title")
        subtitle = QLabel("Browse, search, and verify extracted member profiles stored in the local database.")
        subtitle.setProperty("class", "page-subtitle")
        root.addWidget(title)
        root.addWidget(subtitle)

        # Search & Filter bar
        bar = QHBoxLayout()
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("Search by Member ID, Name, or Phone...")
        self.cmb_lga = QComboBox()
        self.cmb_lga.addItem("All LGAs", "")
        for lga in KATSINA_LGAS:
            self.cmb_lga.addItem(lga, lga)
        btn_search = QPushButton("Search")
        btn_search.setProperty("class", "primary")
        btn_search.clicked.connect(self.refresh)
        bar.addWidget(self.ed_search, 2)
        bar.addWidget(self.cmb_lga, 1)
        bar.addWidget(btn_search)
        root.addLayout(bar)

        # Split: Table (left) + Detail Preview (right)
        split = QHBoxLayout()

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["Member ID", "Full Name", "Gender", "Phone", "LGA", "Ward"]
        )
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self._on_row_selected)
        split.addWidget(self.table, 2)

        detail_card = QFrame()
        detail_card.setProperty("class", "card")
        detail_lay = QVBoxLayout(detail_card)
        detail_lay.setContentsMargins(16, 16, 16, 16)
        detail_hdr = QLabel("Member Profile Preview")
        detail_hdr.setProperty("class", "section-title")
        detail_lay.addWidget(detail_hdr)

        self.photo_lbl = QLabel("No Photo")
        self.photo_lbl.setFixedSize(140, 140)
        self.photo_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.photo_lbl.setStyleSheet("border: 1px solid #CBD5E1; border-radius: 8px; background: #F8FAFC;")
        detail_lay.addWidget(self.photo_lbl, alignment=Qt.AlignmentFlag.AlignCenter)

        self.detail_text = QTextEdit()
        self.detail_text.setReadOnly(True)
        detail_lay.addWidget(self.detail_text, 1)
        split.addWidget(detail_card, 1)

        root.addLayout(split, 1)
        self.refresh()

    def refresh(self) -> None:
        lga = self.cmb_lga.currentData() or None
        search = self.ed_search.text().strip() or None
        self._records = self.db.get_members(lga=lga, search=search, limit=1000)

        self.table.setRowCount(len(self._records))
        for r, m in enumerate(self._records):
            name = m.full_name or " ".join(
                p for p in (m.first_name, m.middle_name, m.last_name) if p
            )
            vals = [m.member_id, name, m.gender or "", m.phone or "", m.lga or "", m.ward or ""]
            for c, val in enumerate(vals):
                self.table.setItem(r, c, QTableWidgetItem(val))

    def _on_row_selected(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        idx = rows[0].row()
        if idx >= len(self._records):
            return
        m = self._records[idx]

        # Resolve photo if available
        self.photo_lbl.setPixmap(QPixmap())
        self.photo_lbl.setText("No Photo")
        if m.photo_relative_path and m.extraction_job_id:
            job = self.db.get_job(m.extraction_job_id)
            if job and job.job_output_dir:
                photo_path = Path(job.job_output_dir) / m.photo_relative_path
                if photo_path.exists():
                    pix = QPixmap(str(photo_path)).scaled(
                        136, 136, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                    )
                    self.photo_lbl.setPixmap(pix)

        lines = [
            f"Member ID: {m.member_id}",
            f"Full Name: {m.full_name or '—'}",
            f"Title: {m.title or '—'}",
            f"Gender: {m.gender or '—'}",
            f"Date of Birth: {m.date_of_birth or '—'}",
            f"Marital Status: {m.marital_status or '—'}",
            f"Phone: {m.phone or '—'}",
            f"Alt Phone: {m.alternate_phone or '—'}",
            f"Email: {m.email or '—'}",
            f"Address: {m.address or '—'}",
            f"Occupation: {m.occupation or '—'}",
            f"State: {m.state or '—'}",
            f"LGA: {m.lga or '—'}",
            f"Ward: {m.ward or '—'}",
            f"Polling Unit: {m.polling_unit or '—'}",
            f"INEC ID: {m.inec_id or '—'}",
            f"Registration Date: {m.registration_date or '—'}",
            f"Payment Status: {m.payment_status or '—'}",
        ]
        self.detail_text.setPlainText("\n".join(lines))
