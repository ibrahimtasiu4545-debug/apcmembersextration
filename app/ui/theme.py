"""Enterprise QSS theme and design tokens for APC Membership Extraction System."""

APP_STYLESHEET = """
QMainWindow, QWidget {
    font-family: "Segoe UI", "Calibri", sans-serif;
    font-size: 13px;
    color: #1E293B;
    background-color: #F1F5F9;
}

QLabel, QCheckBox, QRadioButton {
    background-color: transparent;
}

/* Crisp visible checkboxes */
QCheckBox {
    spacing: 8px;
    padding: 3px 2px;
}
QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1.5px solid #94A3B8;
    background-color: #FFFFFF;
}
QCheckBox::indicator:hover {
    border-color: #0B5D3B;
}
QCheckBox::indicator:checked {
    border: 1.5px solid #0B5D3B;
    background-color: #0B5D3B;
}

/* Sidebar */
#Sidebar {
    background-color: #0F172A;
    border-right: 1px solid #1E293B;
}
#SidebarTitle {
    color: #F8FAFC;
    font-size: 15px;
    font-weight: 700;
    padding: 4px 0;
}
#SidebarSubtitle {
    color: #94A3B8;
    font-size: 11px;
}
QPushButton.nav-btn {
    background-color: transparent;
    color: #CBD5E1;
    border: none;
    border-radius: 8px;
    padding: 10px 14px;
    text-align: left;
    font-size: 13px;
    font-weight: 500;
}
QPushButton.nav-btn:hover {
    background-color: #1E293B;
    color: #FFFFFF;
}
QPushButton.nav-btn[active="true"] {
    background-color: #0B5D3B;
    color: #FFFFFF;
    font-weight: 600;
}

/* Cards */
QFrame.card {
    background-color: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 10px;
}
QLabel.page-title {
    font-size: 22px;
    font-weight: 700;
    color: #0F172A;
    background: transparent;
}
QLabel.page-subtitle {
    font-size: 13px;
    color: #64748B;
    background: transparent;
}
QLabel.section-title {
    font-size: 15px;
    font-weight: 600;
    color: #0F172A;
    background: transparent;
}

/* Buttons */
QPushButton.primary {
    background-color: #0B5D3B;
    color: #FFFFFF;
    border: none;
    border-radius: 7px;
    padding: 9px 18px;
    font-weight: 600;
}
QPushButton.primary:hover {
    background-color: #094D31;
}
QPushButton.primary:disabled {
    background-color: #94A3B8;
}
QPushButton.secondary {
    background-color: #FFFFFF;
    color: #1E293B;
    border: 1px solid #CBD5E1;
    border-radius: 7px;
    padding: 8px 16px;
    font-weight: 500;
}
QPushButton.secondary:hover {
    background-color: #F8FAFC;
    border-color: #94A3B8;
}
QPushButton.danger {
    background-color: #DC2626;
    color: #FFFFFF;
    border: none;
    border-radius: 7px;
    padding: 8px 16px;
    font-weight: 600;
}
QPushButton.danger:hover {
    background-color: #B91C1C;
}

/* Inputs */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QTextEdit, QPlainTextEdit {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    padding: 7px 10px;
    color: #0F172A;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border-color: #0B5D3B;
}

/* Tables */
QTableWidget {
    background-color: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 8px;
    gridline-color: #F1F5F9;
    selection-background-color: #E8F3EE;
    selection-color: #0F172A;
}
QHeaderView::section {
    background-color: #F8FAFC;
    color: #475569;
    font-weight: 600;
    padding: 8px 10px;
    border: none;
    border-bottom: 1px solid #E2E8F0;
}

/* Progress Bar */
QProgressBar {
    background-color: #E2E8F0;
    border: none;
    border-radius: 6px;
    height: 12px;
    text-align: center;
    font-size: 11px;
}
QProgressBar::chunk {
    background-color: #0B5D3B;
    border-radius: 6px;
}
"""
