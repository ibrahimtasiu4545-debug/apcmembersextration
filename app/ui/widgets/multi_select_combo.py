"""Professional multi-select / single-select checkable dropdown widget."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QListView,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class MultiSelectLgaWidget(QWidget):
    """Clean dropdown with Single/Multiple selection, Select All, Clear All, and dynamic item reload."""

    selection_changed = Signal(list)

    def __init__(
        self,
        items: list[str],
        parent: QWidget | None = None,
        entity_plural: str = "LGAs",
        all_label: str | None = None,
        empty_label: str | None = None,
        show_single_mode_btn: bool = True,
    ) -> None:
        super().__init__(parent)
        self._items = list(items)
        self._entity_plural = entity_plural
        self._all_label = all_label
        self._empty_label = empty_label or f"None selected — click to choose {entity_plural}"
        self._single_mode = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)

        self.combo = QComboBox()
        self.combo.setEditable(True)
        self.combo.lineEdit().setReadOnly(True)
        self.combo.lineEdit().setStyleSheet(
            "background: transparent; color: #0F172A; border: none; padding: 2px 6px;"
        )
        self.combo.setMinimumHeight(36)

        self.list_view = QListView()
        self.list_view.setStyleSheet(
            "QListView { background: #FFFFFF; border: 1px solid #CBD5E1; padding: 4px; }"
            "QListView::item { padding: 5px 8px; }"
            "QListView::item:hover { background: #E8F3EE; }"
            "QListView::indicator { width: 15px; height: 15px; border: 1.5px solid #94A3B8; border-radius: 3px; background: #FFFFFF; }"
            "QListView::indicator:checked { border: 1.5px solid #0B5D3B; background: #0B5D3B; }"
        )
        self.combo.setView(self.list_view)

        self.model = QStandardItemModel(self.combo)
        for text in self._items:
            item = QStandardItem(text)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            item.setData(Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
            self.model.appendRow(item)
        self.combo.setModel(self.model)

        self.model.itemChanged.connect(self._on_item_changed)
        self.list_view.pressed.connect(self._on_item_pressed)

        self.btn_mode = QPushButton("Select One by One")
        self.btn_mode.setProperty("class", "secondary")
        self.btn_mode.setCheckable(True)
        self.btn_mode.setToolTip(f"Toggle between Multiple and One-by-One {entity_plural} selection")
        self.btn_mode.clicked.connect(self._toggle_mode)
        self.btn_mode.setVisible(show_single_mode_btn)

        self.btn_all = QPushButton(f"Select All {entity_plural}")
        self.btn_all.setProperty("class", "secondary")
        self.btn_all.clicked.connect(lambda: self.set_all_checked(True))

        self.btn_clear = QPushButton("Deselect All")
        self.btn_clear.setProperty("class", "secondary")
        self.btn_clear.clicked.connect(lambda: self.set_all_checked(False))

        top_row.addWidget(self.combo, 1)
        if show_single_mode_btn:
            top_row.addWidget(self.btn_mode)
        top_row.addWidget(self.btn_all)
        top_row.addWidget(self.btn_clear)
        layout.addLayout(top_row)

        self._update_display_text()

    def set_items(
        self,
        items: list[str],
        checked_by_default: bool = True,
        preserve_selection: Optional[set[str]] = None,
    ) -> None:
        """Replace dropdown items dynamically while optionally preserving checked items."""
        self._items = list(items)
        self.model.blockSignals(True)
        self.model.clear()
        for text in self._items:
            item = QStandardItem(text)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            if preserve_selection is not None:
                is_chk = text in preserve_selection
            else:
                is_chk = checked_by_default
            item.setData(
                Qt.CheckState.Checked if is_chk else Qt.CheckState.Unchecked,
                Qt.ItemDataRole.CheckStateRole,
            )
            self.model.appendRow(item)
        self.model.blockSignals(False)
        self._update_display_text()

    def total_items(self) -> int:
        return self.model.rowCount()

    def _on_item_pressed(self, index) -> None:
        item = self.model.itemFromIndex(index)
        if item is None:
            return
        if self._single_mode:
            self.model.blockSignals(True)
            for row in range(self.model.rowCount()):
                other = self.model.item(row)
                other.setCheckState(
                    Qt.CheckState.Checked if row == index.row() else Qt.CheckState.Unchecked
                )
            self.model.blockSignals(False)
            self._update_display_text()
            self.selection_changed.emit(self.selected_items())
            self.combo.hidePopup()
        else:
            new_state = (
                Qt.CheckState.Unchecked
                if item.checkState() == Qt.CheckState.Checked
                else Qt.CheckState.Checked
            )
            item.setCheckState(new_state)

    def _on_item_changed(self, _item: QStandardItem) -> None:
        self._update_display_text()
        self.selection_changed.emit(self.selected_items())

    def _toggle_mode(self, checked: bool) -> None:
        self._single_mode = checked
        self.btn_mode.setText("One-by-One: ON" if checked else "Select One by One")
        self.btn_all.setEnabled(not checked)
        if checked:
            selected = self.selected_items()
            first = selected[0] if selected else self._items[0]
            self.model.blockSignals(True)
            for row in range(self.model.rowCount()):
                it = self.model.item(row)
                it.setCheckState(
                    Qt.CheckState.Checked if it.text() == first else Qt.CheckState.Unchecked
                )
            self.model.blockSignals(False)
            self._update_display_text()
            self.selection_changed.emit(self.selected_items())

    def set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.model.blockSignals(True)
        for row in range(self.model.rowCount()):
            self.model.item(row).setCheckState(state)
        self.model.blockSignals(False)
        self._update_display_text()
        self.selection_changed.emit(self.selected_items())

    def selected_items(self) -> list[str]:
        return [
            self.model.item(r).text()
            for r in range(self.model.rowCount())
            if self.model.item(r).checkState() == Qt.CheckState.Checked
        ]

    def _update_display_text(self) -> None:
        sel = self.selected_items()
        total = self.model.rowCount()
        if total == 0:
            text = self._empty_label
        elif len(sel) == 0:
            text = f"None selected — click to choose {self._entity_plural}"
        elif len(sel) == total:
            text = self._all_label or f"All {total} {self._entity_plural} selected"
        elif len(sel) <= 3:
            text = ", ".join(sel)
        else:
            text = f"{', '.join(sel[:2])} +{len(sel) - 2} more ({len(sel)} {self._entity_plural})"
        self.combo.lineEdit().setText(text)
