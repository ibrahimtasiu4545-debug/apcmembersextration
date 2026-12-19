"""Dashboard KPI StatCard widget."""

from __future__ import annotations

from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout


class StatCard(QFrame):
    """Clean enterprise KPI card displaying a metric label, value, and subtitle."""

    def __init__(self, title: str, value: str = "0", subtitle: str = "", accent: str = "#0B5D3B") -> None:
        super().__init__()
        self.setProperty("class", "card")
        self.setStyleSheet(
            f"QFrame {{ background: #FFFFFF; border: 1px solid #E2E8F0; border-left: 4px solid {accent}; border-radius: 10px; }}"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(4)

        self.title_lbl = QLabel(title)
        self.title_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #64748B; border: none;")
        layout.addWidget(self.title_lbl)

        self.value_lbl = QLabel(value)
        self.value_lbl.setStyleSheet("font-size: 24px; font-weight: 700; color: #0F172A; border: none;")
        layout.addWidget(self.value_lbl)

        self.sub_lbl = QLabel(subtitle)
        self.sub_lbl.setStyleSheet("font-size: 11px; color: #94A3B8; border: none;")
        if subtitle:
            layout.addWidget(self.sub_lbl)

    def set_value(self, value: int | str) -> None:
        if isinstance(value, int):
            self.value_lbl.setText(f"{value:,}")
        else:
            self.value_lbl.setText(str(value))
