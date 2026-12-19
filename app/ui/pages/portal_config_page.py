"""Portal Configuration & Secure Login Credential Management page."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.browser.playwright_service import PlaywrightService
from app.browser.portal_client import PortalClient
from app.config.settings import AppSettings, get_default_data_dir
from app.core.security import CredentialManager


class _PortalTestWorker(QObject):
    finished = Signal(bool, str)

    def __init__(
        self,
        mode: str,
        login_url: str,
        username: str,
        password: str,
        headless: bool,
        session_path: Path,
    ) -> None:
        super().__init__()
        self.mode = mode
        self.login_url = login_url
        self.username = username
        self.password = password
        self.headless = headless
        self.session_path = session_path

    def run(self) -> None:
        svc = PlaywrightService(headless=self.headless, storage_state_path=self.session_path)
        try:
            svc.start()
            client = PortalClient(svc)
            if self.mode == "connection":
                st = client.test_connection(self.login_url)
                self.finished.emit(st.reachable, st.message)
            elif self.mode == "login":
                st = client.login(self.login_url, self.username, self.password)
                self.finished.emit(st.authenticated, st.message)
            elif self.mode == "navigation":
                st = client.login(self.login_url, self.username, self.password)
                if not st.authenticated:
                    self.finished.emit(False, st.message)
                    return
                client.navigate_to_all_members()
                opts = client.inspect_filter_options()
                self.finished.emit(
                    True,
                    f"Navigation verified. Found {len(opts.lgas)} LGA options and page sizes {opts.page_sizes}.",
                )
        except Exception as exc:
            self.finished.emit(False, str(exc))
        finally:
            svc.stop()


class PortalConfigPage(QWidget):
    """Configures portal URLs, encrypted credentials, and verifies connection/login/navigation."""

    def __init__(self, settings: AppSettings, cred_mgr: CredentialManager) -> None:
        super().__init__()
        self.settings = settings
        self.cred_mgr = cred_mgr
        self._test_thread: Optional[QThread] = None
        self._test_worker: Optional[_PortalTestWorker] = None
        self._build_ui()
        self._load_values()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(18)

        title = QLabel("Portal Configuration & Credentials")
        title.setProperty("class", "page-title")
        subtitle = QLabel(
            "Configure the APC portal URL and administrator credentials. Passwords are stored in encrypted OS credential storage."
        )
        subtitle.setProperty("class", "page-subtitle")
        root.addWidget(title)
        root.addWidget(subtitle)

        card = QFrame()
        card.setProperty("class", "card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(20, 20, 20, 20)
        card_layout.setSpacing(14)

        form = QFormLayout()
        form.setSpacing(12)

        self.ed_portal_url = QLineEdit()
        self.ed_login_url = QLineEdit()
        self.ed_username = QLineEdit()
        self.ed_username.setPlaceholderText("Authorized administrator email or username")

        pass_row = QHBoxLayout()
        self.ed_password = QLineEdit()
        self.ed_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_password.setPlaceholderText("Enter portal password")
        self.btn_toggle_pass = QPushButton("Show")
        self.btn_toggle_pass.setProperty("class", "secondary")
        self.btn_toggle_pass.setFixedWidth(75)
        self.btn_toggle_pass.clicked.connect(self._toggle_password_visibility)
        pass_row.addWidget(self.ed_password, 1)
        pass_row.addWidget(self.btn_toggle_pass)

        self.chk_headless = QCheckBox(
            "Run browser in headless mode (uncheck to watch browser window during testing or verification)"
        )

        form.addRow("Target Website URL:", self.ed_portal_url)
        form.addRow("Portal Login URL:", self.ed_login_url)
        form.addRow("Admin Username / Email:", self.ed_username)
        form.addRow("Password:", pass_row)
        form.addRow("Browser Mode:", self.chk_headless)
        card_layout.addLayout(form)

        # Action buttons
        btn_row = QHBoxLayout()
        self.btn_save = QPushButton("Save Credentials")
        self.btn_save.setProperty("class", "primary")
        self.btn_save.clicked.connect(self._save_credentials)

        self.btn_test_conn = QPushButton("Test Connection")
        self.btn_test_conn.setProperty("class", "secondary")
        self.btn_test_conn.clicked.connect(lambda: self._run_test("connection"))

        self.btn_test_login = QPushButton("Test Login")
        self.btn_test_login.setProperty("class", "secondary")
        self.btn_test_login.clicked.connect(lambda: self._run_test("login"))

        self.btn_test_nav = QPushButton("Test Navigation")
        self.btn_test_nav.setProperty("class", "secondary")
        self.btn_test_nav.clicked.connect(lambda: self._run_test("navigation"))

        btn_row.addWidget(self.btn_save)
        btn_row.addWidget(self.btn_test_conn)
        btn_row.addWidget(self.btn_test_login)
        btn_row.addWidget(self.btn_test_nav)
        btn_row.addStretch()
        card_layout.addLayout(btn_row)

        # Status banner
        self.status_banner = QLabel("Status: Not tested yet.")
        self.status_banner.setWordWrap(True)
        self.status_banner.setStyleSheet(
            "background: #F8FAFC; border: 1px solid #CBD5E1; border-radius: 6px; padding: 10px; color: #334155;"
        )
        card_layout.addWidget(self.status_banner)

        root.addWidget(card)
        root.addStretch()

    def _load_values(self) -> None:
        self.ed_portal_url.setText(self.settings.portal_url)
        self.ed_login_url.setText(self.settings.login_url)
        self.ed_username.setText(self.settings.portal_username)
        self.chk_headless.setChecked(self.settings.headless_browser)
        if self.settings.portal_username:
            saved_pw = self.cred_mgr.get_password(self.settings.portal_username)
            if saved_pw:
                self.ed_password.setText(saved_pw)

    def _toggle_password_visibility(self) -> None:
        if self.ed_password.echoMode() == QLineEdit.EchoMode.Password:
            self.ed_password.setEchoMode(QLineEdit.EchoMode.Normal)
            self.btn_toggle_pass.setText("Hide")
        else:
            self.ed_password.setEchoMode(QLineEdit.EchoMode.Password)
            self.btn_toggle_pass.setText("Show")

    def _save_credentials(self) -> None:
        username = self.ed_username.text().strip()
        password = self.ed_password.text()
        if not username or not password:
            QMessageBox.warning(self, "Missing Credentials", "Please enter both username and password.")
            return

        self.settings.portal_url = self.ed_portal_url.text().strip()
        self.settings.login_url = self.ed_login_url.text().strip()
        self.settings.portal_username = username
        self.settings.headless_browser = self.chk_headless.isChecked()
        self.settings.save()
        self.cred_mgr.save_password(username, password)
        self._set_status(True, f"Credentials securely saved for '{username}'.")

    def _set_status(self, ok: bool, msg: str) -> None:
        if ok:
            self.status_banner.setStyleSheet(
                "background: #ECFDF5; border: 1px solid #6EE7B7; border-radius: 6px; padding: 10px; color: #065F46;"
            )
        else:
            self.status_banner.setStyleSheet(
                "background: #FEF2F2; border: 1px solid #FCA5A5; border-radius: 6px; padding: 10px; color: #991B1B;"
            )
        self.status_banner.setText(f"Status: {msg}")

    def _set_buttons_enabled(self, enabled: bool) -> None:
        for btn in (self.btn_save, self.btn_test_conn, self.btn_test_login, self.btn_test_nav):
            btn.setEnabled(enabled)

    def _run_test(self, mode: str) -> None:
        login_url = self.ed_login_url.text().strip()
        username = self.ed_username.text().strip()
        password = self.ed_password.text()
        if mode in ("login", "navigation") and (not username or not password):
            QMessageBox.warning(self, "Credentials Required", "Enter username and password first.")
            return

        self._set_buttons_enabled(False)
        self.status_banner.setStyleSheet(
            "background: #EFF6FF; border: 1px solid #93C5FD; border-radius: 6px; padding: 10px; color: #1E40AF;"
        )
        self.status_banner.setText(f"Running {mode} verification in Playwright...")

        session_path = get_default_data_dir() / "session_state.json"
        self._test_thread = QThread()
        self._test_worker = _PortalTestWorker(
            mode=mode,
            login_url=login_url,
            username=username,
            password=password,
            headless=self.chk_headless.isChecked(),
            session_path=session_path,
        )
        self._test_worker.moveToThread(self._test_thread)
        self._test_thread.started.connect(self._test_worker.run)
        self._test_worker.finished.connect(self._on_test_finished)
        self._test_worker.finished.connect(self._test_thread.quit)
        self._test_thread.start()

    def _on_test_finished(self, ok: bool, msg: str) -> None:
        self._set_buttons_enabled(True)
        self._set_status(ok, msg)
