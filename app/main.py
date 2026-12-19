"""Application entry point for APC Membership Data Extraction & Reporting System."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from app.config.settings import AppSettings
from app.core.logging_config import setup_logging
from app.core.security import CredentialManager
from app.storage.database import DatabaseManager
from app.ui.main_window import MainWindow
from app.ui.theme import APP_STYLESHEET


def main() -> int:
    setup_logging()
    settings = AppSettings.load()
    db = DatabaseManager(settings.database_path)
    cred_mgr = CredentialManager()

    app = QApplication(sys.argv)
    app.setStyleSheet(APP_STYLESHEET)

    window = MainWindow(db=db, settings=settings, cred_mgr=cred_mgr)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
