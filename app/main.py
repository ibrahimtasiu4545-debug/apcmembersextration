"""Application entry point for APC Membership Data Extraction & Reporting System."""

from __future__ import annotations

import argparse
import sys

from PySide6.QtWidgets import QApplication

from app.config.settings import AppSettings
from app.core.logging_config import setup_logging
from app.core.security import CredentialManager
from app.storage.database import DatabaseManager
from app.ui.main_window import MainWindow
from app.ui.theme import APP_STYLESHEET


def main() -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--start-preset", dest="start_preset", default=None)
    parser.add_argument("--no-auto-resume", dest="no_auto_resume", action="store_true")
    args, qt_args = parser.parse_known_args(sys.argv[1:])

    setup_logging()
    settings = AppSettings.load()
    db = DatabaseManager(settings.database_path)
    cred_mgr = CredentialManager()

    app = QApplication([sys.argv[0], *qt_args])
    app.setStyleSheet(APP_STYLESHEET)

    window = MainWindow(
        db=db,
        settings=settings,
        cred_mgr=cred_mgr,
        auto_start_preset=args.start_preset,
        auto_resume=not args.no_auto_resume,
    )
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
