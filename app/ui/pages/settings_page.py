"""Application Settings & Data Retention page."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.config.settings import AppSettings
from app.storage.database import DatabaseManager
from app.storage.retention import RetentionManager


class SettingsPage(QWidget):
    """Manage export destination, default extraction parameters, and data retention."""

    def __init__(self, db: DatabaseManager, settings: AppSettings) -> None:
        super().__init__()
        self.db = db
        self.settings = settings
        self.retention = RetentionManager(db)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(16)

        title = QLabel("Application Settings & Retention")
        title.setProperty("class", "page-title")
        subtitle = QLabel("Configure export folder locations, default extraction limits, and data retention.")
        subtitle.setProperty("class", "page-subtitle")
        root.addWidget(title)
        root.addWidget(subtitle)

        card = QFrame()
        card.setProperty("class", "card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 20, 20, 20)
        form = QFormLayout()

        dir_row = QHBoxLayout()
        self.ed_exports_dir = QLineEdit(self.settings.exports_root_dir)
        btn_browse = QPushButton("Browse...")
        btn_browse.setProperty("class", "secondary")
        btn_browse.clicked.connect(self._browse_dir)
        dir_row.addWidget(self.ed_exports_dir, 1)
        dir_row.addWidget(btn_browse)

        self.spn_retention = QSpinBox()
        self.spn_retention.setRange(0, 3650)
        self.spn_retention.setValue(self.settings.retention_days)
        self.spn_retention.setSpecialValueText("Disabled (Keep Indefinitely)")

        self.chk_allow_photos = QCheckBox("Allow member photograph capture when authorized")
        self.chk_allow_photos.setChecked(self.settings.allow_photo_capture)

        self.chk_encrypt_exports = QCheckBox("Enable sensitive export archive encryption option")
        self.chk_encrypt_exports.setChecked(self.settings.encrypt_sensitive_exports)

        self.chk_auto_resume = QCheckBox(
            "Automatically check for and resume unfinished extraction jobs on launch"
        )
        self.chk_auto_resume.setChecked(self.settings.auto_resume_unfinished_jobs)

        form.addRow("Exports Root Directory:", dir_row)
        form.addRow("Data Retention (Days):", self.spn_retention)
        form.addRow("Photographs:", self.chk_allow_photos)
        form.addRow("Archive Encryption:", self.chk_encrypt_exports)
        form.addRow("Startup Recovery:", self.chk_auto_resume)
        lay.addLayout(form)

        btn_row = QHBoxLayout()
        btn_save = QPushButton("Save Settings")
        btn_save.setProperty("class", "primary")
        btn_save.clicked.connect(self._save)

        btn_purge = QPushButton("Purge Expired Jobs Now")
        btn_purge.setProperty("class", "secondary")
        btn_purge.clicked.connect(self._purge_now)

        btn_row.addWidget(btn_save)
        btn_row.addWidget(btn_purge)
        btn_row.addStretch()
        lay.addLayout(btn_row)

        root.addWidget(card)
        root.addStretch()

    def _browse_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Exports Root Directory", self.ed_exports_dir.text())
        if folder:
            self.ed_exports_dir.setText(folder)

    def _save(self) -> None:
        self.settings.exports_root_dir = self.ed_exports_dir.text().strip()
        self.settings.retention_days = self.spn_retention.value()
        self.settings.allow_photo_capture = self.chk_allow_photos.isChecked()
        self.settings.encrypt_sensitive_exports = self.chk_encrypt_exports.isChecked()
        self.settings.auto_resume_unfinished_jobs = self.chk_auto_resume.isChecked()
        self.settings.save()
        QMessageBox.information(self, "Settings Saved", "Application settings updated successfully.")

    def _purge_now(self) -> None:
        days = self.spn_retention.value()
        if days <= 0:
            QMessageBox.information(self, "Retention Disabled", "Set retention days > 0 to purge expired jobs.")
            return
        count = self.retention.purge_expired_jobs(days)
        QMessageBox.information(self, "Purge Complete", f"Purged {count} expired extraction job(s).")
