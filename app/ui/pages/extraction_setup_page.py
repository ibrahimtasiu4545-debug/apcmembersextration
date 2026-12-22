"""Guided Extraction Setup Configuration Wizard page."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.config.constants import (
    ALL_SELECTABLE_FIELDS,
    DEFAULT_SELECTED_FIELDS,
    FIELD_LABELS,
    KATSINA_LGAS,
    OutputFormat,
    SENSITIVE_DETAIL_FIELDS,
    TARGET_STATE,
    WordReportMode,
)
from app.config.settings import AppSettings, get_default_data_dir
from app.core.security import CredentialManager
from app.extraction.worker import WardFetchWorker, start_worker_thread
from app.models.job import ExtractionConfig
from app.storage.database import DatabaseManager
from app.ui.widgets.multi_select_combo import MultiSelectLgaWidget


class ExtractionSetupPage(QWidget):
    """Guided configuration wizard for creating and confirming an extraction job."""

    start_job_requested = Signal(object)  # ExtractionConfig

    def __init__(
        self,
        settings: AppSettings,
        db: Optional[DatabaseManager] = None,
        cred_mgr: Optional[CredentialManager] = None,
    ) -> None:
        super().__init__()
        self.settings = settings
        self.db = db
        self.cred_mgr = cred_mgr
        self._ward_thread: Optional[QThread] = None
        self._ward_worker: Optional[WardFetchWorker] = None
        # Maps display label in ward_selector -> (lga, ward_name)
        self._ward_item_map: dict[str, tuple[str, str]] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        container = QWidget()
        root = QVBoxLayout(container)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(18)

        title = QLabel("New Extraction Setup")
        title.setProperty("class", "page-title")
        subtitle = QLabel(
            "Configure geographical scope (LGA, Ward & Polling Unit organization), authorized fields, and report formats."
        )
        subtitle.setProperty("class", "page-subtitle")
        subtitle.setWordWrap(True)
        root.addWidget(title)
        root.addWidget(subtitle)

        # Saved Setup Presets Bar
        preset_card = QFrame()
        preset_card.setProperty("class", "card")
        preset_lay = QHBoxLayout(preset_card)
        preset_lay.setContentsMargins(18, 12, 18, 12)
        preset_lay.setSpacing(10)

        self.cmb_presets = QComboBox()
        self.cmb_presets.setMinimumWidth(260)
        self.cmb_presets.currentIndexChanged.connect(self._load_selected_preset)
        btn_load_preset = QPushButton("Load Setup")
        btn_load_preset.setProperty("class", "secondary")
        btn_load_preset.clicked.connect(self._load_selected_preset)

        btn_save_preset = QPushButton("Save Current Setup")
        btn_save_preset.setProperty("class", "primary")
        btn_save_preset.clicked.connect(self._save_current_preset)

        btn_del_preset = QPushButton("Delete")
        btn_del_preset.setProperty("class", "secondary")
        btn_del_preset.clicked.connect(self._delete_selected_preset)

        preset_lay.addWidget(QLabel("<b>Saved Setups:</b>"))
        preset_lay.addWidget(self.cmb_presets, 1)
        preset_lay.addWidget(btn_load_preset)
        preset_lay.addWidget(btn_save_preset)
        preset_lay.addWidget(btn_del_preset)
        root.addWidget(preset_card)

        # 1. Geographical Scope & Job Identity
        scope_card = QFrame()
        scope_card.setProperty("class", "card")
        scope_lay = QVBoxLayout(scope_card)
        scope_lay.setContentsMargins(20, 18, 20, 18)
        scope_lay.setSpacing(12)

        scope_hdr = QLabel("1. Geographical Scope & Job Identity")
        scope_hdr.setProperty("class", "section-title")
        scope_lay.addWidget(scope_hdr)

        form1 = QFormLayout()
        form1.setSpacing(10)
        form1.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.ed_job_name = QLineEdit(
            f"Katsina Extraction {datetime.now().strftime('%Y-%m-%d %H:%M')}"
        )
        self.cmb_state = QComboBox()
        self.cmb_state.addItem(TARGET_STATE)

        self.lga_selector = MultiSelectLgaWidget(KATSINA_LGAS)
        self.lga_selector.selection_changed.connect(self._on_lgas_changed)

        # LGA-dependent Ward selector + Live Portal Ward loader
        ward_container = QWidget()
        ward_vlay = QVBoxLayout(ward_container)
        ward_vlay.setContentsMargins(0, 0, 0, 0)
        ward_vlay.setSpacing(6)

        ward_top = QHBoxLayout()
        ward_top.setSpacing(8)
        self.ward_selector = MultiSelectLgaWidget(
            [],
            entity_plural="Wards",
            empty_label="All wards (select specific LGA(s) above to choose wards)",
            show_single_mode_btn=False,
        )
        self.btn_load_wards = QPushButton("Load Wards from Portal")
        self.btn_load_wards.setProperty("class", "secondary")
        self.btn_load_wards.setToolTip(
            "Fetch the live ward list for the selected LGA(s) directly from the APC portal"
        )
        self.btn_load_wards.clicked.connect(self._fetch_wards_from_portal)
        ward_top.addWidget(self.ward_selector, 1)
        ward_top.addWidget(self.btn_load_wards)
        ward_vlay.addLayout(ward_top)

        self.lbl_ward_status = QLabel(
            "Select one or more LGAs to choose specific wards, or leave all wards selected."
        )
        self.lbl_ward_status.setStyleSheet("color: #475569; font-size: 11px;")
        ward_vlay.addWidget(self.lbl_ward_status)

        self.ed_wards = QLineEdit()
        self.ed_wards.setPlaceholderText(
            "Optional manual ward names (comma-separated, used only if no wards are checked above)"
        )
        ward_vlay.addWidget(self.ed_wards)

        # Multi-age-group Male/Female quota matrix per Polling Unit
        demo_box = QFrame()
        demo_box.setObjectName("DemoBox")
        demo_box.setStyleSheet(
            "#DemoBox { background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 8px; padding: 8px; }"
        )
        demo_grid = QGridLayout(demo_box)
        demo_grid.setSpacing(8)
        demo_grid.addWidget(QLabel("<b>Age Group</b>"), 0, 0)
        demo_grid.addWidget(QLabel("<b>Males / PU</b>"), 0, 1)
        demo_grid.addWidget(QLabel("<b>Females / PU</b>"), 0, 2)
        demo_grid.addWidget(QLabel("<b>Row Total</b>"), 0, 3)

        self.age_quota_rows: dict[str, tuple[QCheckBox, QSpinBox, QSpinBox, QLabel]] = {}
        age_options = [
            ("18-35", "18-35"),
            ("36-49", "36-49"),
            ("50+", "50+"),
            ("ANY", "Any Age (Random)"),
        ]
        for r_idx, (age_key, age_display) in enumerate(age_options, start=1):
            chk_age = QCheckBox(age_display)
            spn_m = QSpinBox()
            spn_m.setRange(0, 500)
            spn_m.setValue(0)
            spn_f = QSpinBox()
            spn_f.setRange(0, 500)
            spn_f.setValue(0)
            lbl_row_tot = QLabel("0")
            lbl_row_tot.setStyleSheet("font-weight: 600; color: #334155;")

            chk_age.stateChanged.connect(self._update_quota_totals)
            spn_m.valueChanged.connect(lambda v, c=chk_age: self._on_quota_spin_changed(v, c))
            spn_f.valueChanged.connect(lambda v, c=chk_age: self._on_quota_spin_changed(v, c))

            demo_grid.addWidget(chk_age, r_idx, 0)
            demo_grid.addWidget(spn_m, r_idx, 1)
            demo_grid.addWidget(spn_f, r_idx, 2)
            demo_grid.addWidget(lbl_row_tot, r_idx, 3)
            self.age_quota_rows[age_key] = (chk_age, spn_m, spn_f, lbl_row_tot)

        self.lbl_quota_grand_total = QLabel("Total Selected per PU: 0 (0 Males, 0 Females)")
        self.lbl_quota_grand_total.setStyleSheet(
            "font-weight: 700; color: #0B5D3B; padding-top: 4px;"
        )
        demo_grid.addWidget(self.lbl_quota_grand_total, len(age_options) + 1, 0, 1, 4)

        self.cmb_gender = QComboBox()
        self.cmb_gender.addItem("All Genders (used when no age quotas above are checked)", "")
        self.cmb_gender.addItem("Male Only", "Male")
        self.cmb_gender.addItem("Female Only", "Female")

        form1.addRow("Job Name:", self.ed_job_name)
        form1.addRow("State:", self.cmb_state)
        form1.addRow("Target LGA(s):", self.lga_selector)
        form1.addRow("Target Ward(s):", ward_container)
        form1.addRow("Age & Gender Quotas:", demo_box)
        form1.addRow("Default Gender:", self.cmb_gender)
        scope_lay.addLayout(form1)

        geo_note = QLabel(
            "Extracted records are automatically organized by LGA → Ward → Polling Unit."
        )
        geo_note.setStyleSheet("color: #0B5D3B; font-size: 12px; font-weight: 500;")
        scope_lay.addWidget(geo_note)
        root.addWidget(scope_card)

        # 2. Fields & Detail Extraction
        fields_card = QFrame()
        fields_card.setProperty("class", "card")
        fields_lay = QVBoxLayout(fields_card)
        fields_lay.setContentsMargins(20, 18, 20, 18)
        fields_lay.setSpacing(10)

        fields_hdr_row = QHBoxLayout()
        fields_hdr = QLabel("2. Member Fields & Detail Extraction")
        fields_hdr.setProperty("class", "section-title")
        fields_hdr_row.addWidget(fields_hdr)
        fields_hdr_row.addStretch()

        btn_fields_all = QPushButton("Select All Fields")
        btn_fields_all.setProperty("class", "secondary")
        btn_fields_all.clicked.connect(lambda: self._set_all_fields(True))

        btn_fields_default = QPushButton("Standard Defaults")
        btn_fields_default.setProperty("class", "secondary")
        btn_fields_default.clicked.connect(self._set_default_fields)

        btn_fields_none = QPushButton("Deselect All")
        btn_fields_none.setProperty("class", "secondary")
        btn_fields_none.clicked.connect(lambda: self._set_all_fields(False))

        fields_hdr_row.addWidget(btn_fields_all)
        fields_hdr_row.addWidget(btn_fields_default)
        fields_hdr_row.addWidget(btn_fields_none)
        fields_lay.addLayout(fields_hdr_row)

        toggles_row = QHBoxLayout()
        self.chk_extract_details = QCheckBox("Open each member's View Details page (Polling Unit, INEC ID, Profile)")
        self.chk_extract_details.setChecked(True)
        self.chk_capture_photos = QCheckBox("Capture authorized member photographs")
        self.chk_capture_photos.setChecked(self.settings.allow_photo_capture)
        toggles_row.addWidget(self.chk_extract_details)
        toggles_row.addWidget(self.chk_capture_photos)
        toggles_row.addStretch()
        fields_lay.addLayout(toggles_row)

        self.field_checks: dict[str, QCheckBox] = {}
        f_grid = QGridLayout()
        f_grid.setSpacing(8)
        for idx, field_key in enumerate(ALL_SELECTABLE_FIELDS):
            label = FIELD_LABELS.get(field_key, field_key)
            is_sensitive = field_key in SENSITIVE_DETAIL_FIELDS
            if is_sensitive:
                label = f"{label} [Restricted]"
            chk = QCheckBox(label)
            chk.setChecked(field_key in DEFAULT_SELECTED_FIELDS and not is_sensitive)
            if is_sensitive:
                chk.setStyleSheet("color: #B45309; font-weight: 600;")
            self.field_checks[field_key] = chk
            f_grid.addWidget(chk, idx // 4, idx % 4)
        fields_lay.addLayout(f_grid)
        root.addWidget(fields_card)

        # 3. Output Formats & Execution Controls
        opts_card = QFrame()
        opts_card.setProperty("class", "card")
        opts_lay = QVBoxLayout(opts_card)
        opts_lay.setContentsMargins(20, 18, 20, 18)
        opts_lay.setSpacing(12)

        opts_hdr = QLabel("3. Output Formats & Execution Parameters")
        opts_hdr.setProperty("class", "section-title")
        opts_lay.addWidget(opts_hdr)

        fmt_row = QHBoxLayout()
        self.chk_json = QCheckBox("Structured JSON (LGA → Ward → Polling Unit)")
        self.chk_json.setChecked(True)
        self.chk_excel = QCheckBox("Excel Workbook (Single file, Ward sheets + Polling Units)")
        self.chk_excel.setChecked(True)
        self.chk_word = QCheckBox("Word Document (10 member records per page)")
        self.chk_word.setChecked(True)
        fmt_row.addWidget(self.chk_json)
        fmt_row.addWidget(self.chk_excel)
        fmt_row.addWidget(self.chk_word)
        fmt_row.addStretch()
        opts_lay.addLayout(fmt_row)

        params_grid = QGridLayout()
        params_grid.setSpacing(12)

        self.cmb_word_mode = QComboBox()
        self.cmb_word_mode.addItem("Aggregate Register (10 records/page)", WordReportMode.AGGREGATE)
        self.cmb_word_mode.addItem("Individual Member Profiles (with Photos)", WordReportMode.INDIVIDUAL_PROFILES)
        self.cmb_word_mode.addItem("Both Register & Individual Profiles", WordReportMode.BOTH)

        self.spn_word_batch = QSpinBox()
        self.spn_word_batch.setRange(10, 2000)
        self.spn_word_batch.setValue(200)

        self.cmb_page_size = QComboBox()
        for sz in (10, 25, 50, 100):
            self.cmb_page_size.addItem(f"{sz} entries per page", sz)
        default_idx = self.cmb_page_size.findData(self.settings.default_page_size)
        if default_idx >= 0:
            self.cmb_page_size.setCurrentIndex(default_idx)

        self.spn_page_delay = QDoubleSpinBox()
        self.spn_page_delay.setRange(0.2, 30.0)
        self.spn_page_delay.setValue(self.settings.default_delay_seconds)

        self.spn_detail_delay = QDoubleSpinBox()
        self.spn_detail_delay.setRange(0.2, 30.0)
        self.spn_detail_delay.setValue(self.settings.default_detail_delay_seconds)

        self.spn_retries = QSpinBox()
        self.spn_retries.setRange(0, 10)
        self.spn_retries.setValue(self.settings.default_max_retries)

        self.spn_sample_limit = QSpinBox()
        self.spn_sample_limit.setRange(0, 100000)
        self.spn_sample_limit.setValue(0)
        self.spn_sample_limit.setSpecialValueText("Unlimited (Full Extraction)")

        self.spn_per_pu = QSpinBox()
        self.spn_per_pu.setRange(0, 10000)
        self.spn_per_pu.setValue(10)
        self.spn_per_pu.setSpecialValueText("All Members per Polling Unit")

        self.chk_headless = QCheckBox("Run headless (background browser)")
        self.chk_headless.setChecked(self.settings.headless_browser)

        params_grid.addWidget(QLabel("Word Report Mode:"), 0, 0)
        params_grid.addWidget(self.cmb_word_mode, 0, 1)
        params_grid.addWidget(QLabel("Profiles per Word File:"), 0, 2)
        params_grid.addWidget(self.spn_word_batch, 0, 3)

        params_grid.addWidget(QLabel("Records per Page:"), 1, 0)
        params_grid.addWidget(self.cmb_page_size, 1, 1)
        params_grid.addWidget(QLabel("Members per Polling Unit:"), 1, 2)
        params_grid.addWidget(self.spn_per_pu, 1, 3)

        params_grid.addWidget(QLabel("Sample Limit (0 = Full):"), 2, 0)
        params_grid.addWidget(self.spn_sample_limit, 2, 1)
        params_grid.addWidget(QLabel("Max Retries:"), 2, 2)
        params_grid.addWidget(self.spn_retries, 2, 3)

        params_grid.addWidget(QLabel("Page Delay (sec):"), 3, 0)
        params_grid.addWidget(self.spn_page_delay, 3, 1)
        params_grid.addWidget(QLabel("Detail Delay (sec):"), 3, 2)
        params_grid.addWidget(self.spn_detail_delay, 3, 3)

        params_grid.addWidget(QLabel("Browser Visibility:"), 4, 0)
        params_grid.addWidget(self.chk_headless, 4, 1, 1, 3)

        opts_lay.addLayout(params_grid)
        root.addWidget(opts_card)

        # 4. Summary & Confirm
        summary_card = QFrame()
        summary_card.setProperty("class", "card")
        sum_lay = QVBoxLayout(summary_card)
        sum_lay.setContentsMargins(20, 18, 20, 18)
        sum_lay.setSpacing(10)

        self.lbl_summary = QLabel("Click 'Preview Summary' or 'Confirm & Start Extraction' to proceed.")
        self.lbl_summary.setWordWrap(True)
        sum_lay.addWidget(self.lbl_summary)

        btn_row = QHBoxLayout()
        btn_preview = QPushButton("Preview Summary")
        btn_preview.setProperty("class", "secondary")
        btn_preview.clicked.connect(self._update_summary)

        btn_start = QPushButton("Confirm & Start Extraction")
        btn_start.setProperty("class", "primary")
        btn_start.setMinimumHeight(40)
        btn_start.clicked.connect(self._confirm_and_start)

        btn_row.addWidget(btn_preview)
        btn_row.addStretch()
        btn_row.addWidget(btn_start)
        sum_lay.addLayout(btn_row)
        root.addWidget(summary_card)

        scroll.setWidget(container)
        outer.addWidget(scroll)
        self._refresh_presets_combo()
        self._on_lgas_changed(self.lga_selector.selected_items())

    def refresh(self) -> None:
        self._on_lgas_changed(self.lga_selector.selected_items())

    def _on_lgas_changed(self, selected_lgas: list[str]) -> None:
        """Reload available wards whenever the selected LGA(s) change."""
        self._ward_item_map.clear()
        if not selected_lgas or len(selected_lgas) == len(KATSINA_LGAS):
            self.ward_selector.set_items([], checked_by_default=True)
            self.lbl_ward_status.setText(
                "All 34 LGAs selected — all wards per LGA will be extracted. Select specific LGA(s) to pick individual wards."
            )
            return

        if not self.db:
            self.ward_selector.set_items([], checked_by_default=True)
            return

        wards_by_lga = self.db.get_wards_for_lgas(selected_lgas)
        display_items: list[str] = []
        multi_lga = len(selected_lgas) > 1
        missing_lgas: list[str] = []
        for lga in selected_lgas:
            w_list = wards_by_lga.get(lga, [])
            if not w_list:
                missing_lgas.append(lga)
            for w in w_list:
                label = f"{lga} — {w}" if multi_lga else w
                display_items.append(label)
                self._ward_item_map[label] = (lga, w)

        self.ward_selector.set_items(display_items, checked_by_default=True)
        if display_items and not missing_lgas:
            self.lbl_ward_status.setText(
                f"{len(display_items)} ward(s) loaded for {', '.join(selected_lgas)}. "
                "Uncheck any wards you do not want to extract."
            )
        elif display_items and missing_lgas:
            self.lbl_ward_status.setText(
                f"{len(display_items)} cached ward(s) loaded. No cached wards yet for: "
                f"{', '.join(missing_lgas)} — click 'Load Wards from Portal' to fetch them."
            )
        else:
            self.lbl_ward_status.setText(
                f"No cached wards yet for {', '.join(selected_lgas)}. "
                "Click 'Load Wards from Portal' to select specific wards, or start to extract all wards."
            )

    def _fetch_wards_from_portal(self) -> None:
        selected_lgas = self.lga_selector.selected_items()
        if not selected_lgas:
            QMessageBox.warning(self, "No LGA Selected", "Please select at least one LGA first.")
            return
        if len(selected_lgas) > 10:
            QMessageBox.information(
                self,
                "Too Many LGAs",
                "Please select up to 10 LGAs at a time when loading live wards from the portal.",
            )
            return
        if not self.db or not self.cred_mgr:
            QMessageBox.warning(self, "Unavailable", "Database or credential manager not configured.")
            return
        username = self.settings.portal_username.strip()
        password = self.cred_mgr.get_password(username) if username else None
        if not username or not password:
            QMessageBox.warning(
                self,
                "Credentials Missing",
                "Please save your portal login credentials in Portal Configuration first.",
            )
            return
        if self._ward_thread and self._ward_thread.isRunning():
            return

        self.btn_load_wards.setEnabled(False)
        self.btn_load_wards.setText("Loading Wards...")
        self.lbl_ward_status.setText(f"Fetching live wards from portal for {', '.join(selected_lgas)}...")

        session_path = get_default_data_dir() / "session_state.json"
        self._ward_worker = WardFetchWorker(
            db=self.db,
            session_state_path=session_path,
            lgas=selected_lgas,
            login_url=self.settings.login_url,
            state=self.cmb_state.currentText(),
            username=username,
            password=password,
            headless=self.settings.headless_browser,
        )
        self._ward_worker.wards_loaded.connect(self._on_portal_wards_loaded)
        self._ward_worker.error_occurred.connect(self._on_portal_wards_error)
        self._ward_thread = start_worker_thread(self._ward_worker)

    def _on_portal_wards_loaded(self, wards_by_lga: dict) -> None:
        self.btn_load_wards.setEnabled(True)
        self.btn_load_wards.setText("Load Wards from Portal")
        self._on_lgas_changed(self.lga_selector.selected_items())
        total = sum(len(v) for v in wards_by_lga.values())
        self.lbl_ward_status.setText(
            f"Loaded {total} live ward(s) from portal. Choose the ward(s) to extract above."
        )

    def _on_portal_wards_error(self, err: str) -> None:
        self.btn_load_wards.setEnabled(True)
        self.btn_load_wards.setText("Load Wards from Portal")
        self.lbl_ward_status.setText(f"Could not load wards from portal: {err}")
        QMessageBox.warning(self, "Load Wards Failed", f"Could not load wards from portal:\n{err}")

    def _presets_file(self) -> Path:
        return get_default_data_dir() / "extraction_presets.json"

    def _load_presets_dict(self) -> dict[str, dict]:
        path = self._presets_file()
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_presets_dict(self, presets: dict[str, dict]) -> None:
        path = self._presets_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(presets, indent=2), encoding="utf-8")

    def _refresh_presets_combo(self, select_name: str = "") -> None:
        presets = self._load_presets_dict()
        self.cmb_presets.blockSignals(True)
        self.cmb_presets.clear()
        self.cmb_presets.addItem("-- Select a saved setup --", "")
        for name in sorted(presets.keys()):
            self.cmb_presets.addItem(name, name)
        if select_name:
            idx = self.cmb_presets.findData(select_name)
            if idx >= 0:
                self.cmb_presets.setCurrentIndex(idx)
        self.cmb_presets.blockSignals(False)

    def _save_current_preset(self) -> None:
        cfg = self._build_config()
        if not cfg:
            return
        default_name = cfg.job_name
        name, ok = QInputDialog.getText(
            self,
            "Save Extraction Setup",
            "Enter a name for this reusable extraction setup:",
            text=default_name,
        )
        if not ok or not name.strip():
            return
        preset_name = name.strip()
        presets = self._load_presets_dict()
        presets[preset_name] = cfg.to_dict()
        self._save_presets_dict(presets)
        self._refresh_presets_combo(select_name=preset_name)
        QMessageBox.information(
            self, "Setup Saved", f"Extraction setup '{preset_name}' saved for future use."
        )

    def _load_selected_preset(self) -> None:
        preset_name = self.cmb_presets.currentData()
        if not preset_name:
            return
        presets = self._load_presets_dict()
        raw = presets.get(preset_name)
        if not raw:
            return
        cfg = ExtractionConfig.from_dict(raw)
        self._apply_config_to_ui(cfg)
        self._update_summary()

    def _delete_selected_preset(self) -> None:
        preset_name = self.cmb_presets.currentData()
        if not preset_name:
            return
        presets = self._load_presets_dict()
        if preset_name in presets:
            del presets[preset_name]
            self._save_presets_dict(presets)
            self._refresh_presets_combo()

    def _apply_config_to_ui(self, cfg: ExtractionConfig) -> None:
        self.ed_job_name.setText(cfg.job_name)
        # LGAs
        target_lgas = set(cfg.lgas) if cfg.lgas else set(KATSINA_LGAS)
        self.lga_selector.model.blockSignals(True)
        for r in range(self.lga_selector.model.rowCount()):
            it = self.lga_selector.model.item(r)
            it.setCheckState(
                Qt.CheckState.Checked if it.text() in target_lgas else Qt.CheckState.Unchecked
            )
        self.lga_selector.model.blockSignals(False)
        self.lga_selector._update_display_text()

        # Wards
        self._on_lgas_changed(self.lga_selector.selected_items())
        if cfg.wards_by_lga:
            if self.ward_selector.total_items() > 0:
                wanted: set[str] = set()
                multi = len(self.lga_selector.selected_items()) > 1
                for lga_name, w_list in cfg.wards_by_lga.items():
                    for w in w_list:
                        wanted.add(f"{lga_name} — {w}" if multi else w)
                self.ward_selector.model.blockSignals(True)
                for r in range(self.ward_selector.model.rowCount()):
                    it = self.ward_selector.model.item(r)
                    it.setCheckState(
                        Qt.CheckState.Checked if it.text() in wanted else Qt.CheckState.Unchecked
                    )
                self.ward_selector.model.blockSignals(False)
                self.ward_selector._update_display_text()
            else:
                first_wards = next(iter(cfg.wards_by_lga.values()), [])
                self.ed_wards.setText(", ".join(first_wards))
        else:
            self.ed_wards.clear()

        # Age & Gender Quotas
        quota_map = {q["age_group"]: q for q in cfg.demographic_quotas}
        for age_label, (chk_age, spn_m, spn_f, _lbl) in self.age_quota_rows.items():
            q = quota_map.get(age_label)
            chk_age.blockSignals(True)
            spn_m.blockSignals(True)
            spn_f.blockSignals(True)
            if q:
                chk_age.setChecked(True)
                spn_m.setValue(int(q.get("males", 0)))
                spn_f.setValue(int(q.get("females", 0)))
            else:
                chk_age.setChecked(False)
                spn_m.setValue(0)
                spn_f.setValue(0)
            chk_age.blockSignals(False)
            spn_m.blockSignals(False)
            spn_f.blockSignals(False)
        self._update_quota_totals()

        g_idx = self.cmb_gender.findData(cfg.gender or "")
        if g_idx >= 0:
            self.cmb_gender.setCurrentIndex(g_idx)

        # Fields
        self.chk_extract_details.setChecked(cfg.extract_details)
        self.chk_capture_photos.setChecked(cfg.capture_photos)
        selected_set = set(cfg.selected_fields)
        for key, chk in self.field_checks.items():
            chk.setChecked(key in selected_set)

        # Formats & Execution params
        self.chk_json.setChecked(OutputFormat.JSON in cfg.output_formats)
        self.chk_excel.setChecked(OutputFormat.EXCEL in cfg.output_formats)
        self.chk_word.setChecked(OutputFormat.WORD in cfg.output_formats)
        wm_idx = self.cmb_word_mode.findData(cfg.word_report_mode)
        if wm_idx >= 0:
            self.cmb_word_mode.setCurrentIndex(wm_idx)
        self.spn_word_batch.setValue(cfg.word_batch_size)
        ps_idx = self.cmb_page_size.findData(cfg.page_size)
        if ps_idx >= 0:
            self.cmb_page_size.setCurrentIndex(ps_idx)
        self.spn_per_pu.setValue(cfg.members_per_polling_unit or 0)
        self.spn_sample_limit.setValue(cfg.sample_limit or 0)
        self.spn_page_delay.setValue(cfg.page_delay_seconds)
        self.spn_detail_delay.setValue(cfg.detail_delay_seconds)
        self.spn_retries.setValue(cfg.max_retries)
        self.chk_headless.setChecked(cfg.headless)

    def _on_quota_spin_changed(self, value: int, chk_age: QCheckBox) -> None:
        if value > 0 and not chk_age.isChecked():
            chk_age.blockSignals(True)
            chk_age.setChecked(True)
            chk_age.blockSignals(False)
        self._update_quota_totals()

    def _update_quota_totals(self) -> None:
        total_m = 0
        total_f = 0
        for chk_age, spn_m, spn_f, lbl_row in self.age_quota_rows.values():
            m = spn_m.value()
            f = spn_f.value()
            row_sum = m + f
            lbl_row.setText(str(row_sum))
            if chk_age.isChecked() or row_sum > 0:
                total_m += m
                total_f += f
        grand = total_m + total_f
        self.lbl_quota_grand_total.setText(
            f"Total Selected per PU: {grand} ({total_m} Males, {total_f} Females)"
        )

    def _set_all_fields(self, checked: bool) -> None:
        for key, chk in self.field_checks.items():
            if key == "member_id":
                chk.setChecked(True)
            else:
                chk.setChecked(checked)

    def _set_default_fields(self) -> None:
        for key, chk in self.field_checks.items():
            chk.setChecked(key in DEFAULT_SELECTED_FIELDS and key not in SENSITIVE_DETAIL_FIELDS)

    def _build_config(self) -> Optional[ExtractionConfig]:
        selected_lgas = self.lga_selector.selected_items()
        if not selected_lgas:
            QMessageBox.warning(self, "No LGAs Selected", "Please select at least one LGA from the dropdown.")
            return None

        selected_fields = [k for k, chk in self.field_checks.items() if chk.isChecked()]
        if "member_id" not in selected_fields:
            selected_fields.insert(0, "member_id")

        formats: list[OutputFormat] = []
        if self.chk_json.isChecked():
            formats.append(OutputFormat.JSON)
        if self.chk_excel.isChecked():
            formats.append(OutputFormat.EXCEL)
        if self.chk_word.isChecked():
            formats.append(OutputFormat.WORD)

        wards_by_lga: dict[str, list[str]] = {}
        if self.ward_selector.total_items() > 0:
            checked_labels = self.ward_selector.selected_items()
            if not checked_labels:
                QMessageBox.warning(
                    self,
                    "No Wards Selected",
                    "Please select at least one Ward from the Target Ward(s) dropdown.",
                )
                return None
            # Only restrict wards_by_lga when user selected a subset (or explicit ward list)
            if len(checked_labels) < self.ward_selector.total_items():
                for lbl in checked_labels:
                    pair = self._ward_item_map.get(lbl)
                    if pair:
                        lga_name, ward_name = pair
                        wards_by_lga.setdefault(lga_name, []).append(ward_name)
        else:
            raw_wards = [w.strip() for w in self.ed_wards.text().split(",") if w.strip()]
            if raw_wards:
                for lga in selected_lgas:
                    wards_by_lga[lga] = raw_wards

        sample_val = self.spn_sample_limit.value()
        per_pu_val = self.spn_per_pu.value()

        demographic_quotas: list[dict] = []
        for age_label, (chk_age, spn_m, spn_f, _lbl) in self.age_quota_rows.items():
            if chk_age.isChecked() or spn_m.value() > 0 or spn_f.value() > 0:
                demographic_quotas.append(
                    {
                        "age_group": age_label,
                        "males": spn_m.value(),
                        "females": spn_f.value(),
                    }
                )

        return ExtractionConfig(
            job_name=self.ed_job_name.text().strip() or "APC Extraction Job",
            portal_url=self.settings.portal_url,
            login_url=self.settings.login_url,
            state=self.cmb_state.currentText(),
            lgas=[] if len(selected_lgas) == len(KATSINA_LGAS) else selected_lgas,
            wards_by_lga=wards_by_lga,
            selected_fields=selected_fields,
            extract_details=self.chk_extract_details.isChecked(),
            capture_photos=self.chk_capture_photos.isChecked(),
            output_formats=formats,
            word_report_mode=self.cmb_word_mode.currentData(),
            word_batch_size=self.spn_word_batch.value(),
            page_size=self.cmb_page_size.currentData(),
            page_delay_seconds=self.spn_page_delay.value(),
            detail_delay_seconds=self.spn_detail_delay.value(),
            max_retries=self.spn_retries.value(),
            headless=self.chk_headless.isChecked(),
            sample_limit=sample_val if sample_val > 0 else None,
            members_per_polling_unit=per_pu_val if per_pu_val > 0 else None,
            gender=(self.cmb_gender.currentData() or None),
            demographic_quotas=demographic_quotas,
            destination_dir=self.settings.exports_root_dir,
        )

    def _update_summary(self) -> None:
        cfg = self._build_config()
        if not cfg:
            return
        lga_desc = "All 34 Authorized Katsina LGAs" if not cfg.lgas else ", ".join(cfg.lgas)
        if cfg.wards_by_lga:
            ward_parts = [f"{l}: {', '.join(ws)}" for l, ws in cfg.wards_by_lga.items()]
            ward_desc = "; ".join(ward_parts)
        else:
            ward_desc = "All Wards in selected LGA(s)"
        limit_desc = f"{cfg.sample_limit} records (Sample Mode)" if cfg.sample_limit else "All matching records"
        pu_desc = (
            f"Up to {cfg.members_per_polling_unit} per Polling Unit in every Ward"
            if cfg.members_per_polling_unit
            else "All members per Polling Unit"
        )
        if cfg.demographic_quotas:
            q_strs = [
                f"{q['age_group']} ({q['males']}M, {q['females']}F)"
                for q in cfg.demographic_quotas
            ]
            demo_desc = "Quotas/PU: " + "; ".join(q_strs)
        else:
            demo_desc = f"Gender: {cfg.gender or 'All'} | Age: All"
        outputs_desc = (
            ", ".join(f.value for f in cfg.output_formats)
            if cfg.output_formats
            else "Database Only (export later in Download Records)"
        )
        self.lbl_summary.setText(
            f"<b>Portal:</b> {cfg.portal_url}<br>"
            f"<b>Geographical Scope:</b> {cfg.state} — {lga_desc}<br>"
            f"<b>Wards:</b> {ward_desc}<br>"
            f"<b>Demographics:</b> {demo_desc}<br>"
            f"<b>Organization:</b> LGA → Ward → Polling Unit ({pu_desc})<br>"
            f"<b>Selected Fields ({len(cfg.selected_fields)}):</b> {', '.join(cfg.selected_fields)}<br>"
            f"<b>Extraction Scope:</b> {limit_desc}<br>"
            f"<b>Outputs:</b> {outputs_desc}<br>"
            f"<b>Destination:</b> {cfg.destination_dir}"
        )

    def _confirm_and_start(self) -> None:
        cfg = self._build_config()
        if not cfg:
            return
        self._update_summary()
        self.start_job_requested.emit(cfg)
