"""Modern dark CAD visual theme and bundled Barlow typography for PlasmaNest."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication

FONT_FAMILY = "Barlow"
_BARLOW_LOADED = False


def get_fonts_dir() -> Path:
    """Resolve bundled assets/fonts directory in both source and PyInstaller frozen builds."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cand = Path(meipass) / "assets" / "fonts"
        if cand.is_dir():
            return cand
    return Path(__file__).resolve().parents[2] / "assets" / "fonts"


def load_barlow_fonts(app: Optional[QApplication] = None) -> str:
    """Register all bundled Barlow TTF weights with Qt and apply Barlow as the global QApplication font."""
    global _BARLOW_LOADED
    if not _BARLOW_LOADED:
        fonts_dir = get_fonts_dir()
        if fonts_dir.is_dir():
            for ttf in sorted(fonts_dir.glob("Barlow*.ttf")):
                QFontDatabase.addApplicationFont(str(ttf))
        _BARLOW_LOADED = True

    target_app = app or QApplication.instance()
    if isinstance(target_app, QApplication):
        base_font = QFont(FONT_FAMILY, 10)
        base_font.setStyleHint(QFont.StyleHint.SansSerif)
        target_app.setFont(base_font)
    return FONT_FAMILY


def make_barlow_font(
    point_size: float = 9.5,
    bold: bool = False,
    italic: bool = False,
) -> QFont:
    """Create a Barlow QFont for canvas labels and custom painted text."""
    font = QFont(FONT_FAMILY)
    font.setPointSizeF(float(point_size))
    font.setBold(bold)
    font.setItalic(italic)
    return font


DARK_CAD_STYLESHEET = """
* {
    font-family: "Barlow";
}

QMainWindow, QDialog, QWidget, QMessageBox, QToolTip, QMenu, QMenuBar,
QAbstractItemView, QHeaderView, QTabBar, QStatusBar {
    font-family: "Barlow";
    font-size: 10pt;
}

QMainWindow, QDialog, QWidget {
    background-color: #13171e;
    color: #e2e8f0;
}

QScrollArea, QScrollArea > QWidget > QWidget {
    background-color: transparent;
    border: none;
}

QMenuBar {
    background-color: #0e1218;
    color: #dbe4f0;
    border-bottom: 1px solid #242d3c;
    padding: 2px 6px;
}
QMenuBar::item {
    padding: 5px 11px;
    border-radius: 4px;
}
QMenuBar::item:selected {
    background-color: #243044;
    color: #ffffff;
}
QMenu {
    background-color: #1a202b;
    color: #e2e8f0;
    border: 1px solid #334155;
    border-radius: 6px;
    padding: 4px;
}
QMenu::item {
    padding: 6px 26px 6px 14px;
    border-radius: 4px;
}
QMenu::item:selected {
    background-color: #0284c7;
    color: #ffffff;
}
QMenu::separator {
    height: 1px;
    background: #2c3545;
    margin: 4px 8px;
}

QToolBar {
    background-color: #181e28;
    border-bottom: 1px solid #283244;
    spacing: 4px;
    padding: 5px 8px;
}
QToolBar::separator {
    width: 1px;
    background: #2d384c;
    margin: 4px 5px;
}
QToolButton {
    background-color: #222a38;
    color: #e2e8f0;
    border: 1px solid #323e54;
    border-radius: 6px;
    padding: 5px 10px;
    font-weight: 500;
}
QToolButton:hover {
    background-color: #2b374b;
    border-color: #38bdf8;
    color: #ffffff;
}
QToolButton:pressed {
    background-color: #0369a1;
    border-color: #38bdf8;
}
QToolButton:checked {
    background-color: #0284c7;
    border-color: #38bdf8;
    color: #ffffff;
    font-weight: 600;
}
QToolButton:disabled {
    background-color: #181d26;
    color: #64748b;
    border-color: #252d3a;
}
QToolButton[accent="primary"] {
    background-color: #0284c7;
    border-color: #38bdf8;
    color: #ffffff;
    font-weight: 600;
}
QToolButton[accent="primary"]:hover {
    background-color: #0369a1;
}
QToolButton[accent="success"] {
    background-color: #059669;
    border-color: #34d399;
    color: #ffffff;
    font-weight: 600;
}
QToolButton[accent="success"]:hover {
    background-color: #047857;
}
QToolButton[accent="amber"] {
    background-color: #b45309;
    border-color: #fbbf24;
    color: #ffffff;
    font-weight: 600;
}
QToolButton[accent="amber"]:hover {
    background-color: #92400e;
}
QToolButton[accent="purple"] {
    background-color: #6d28d9;
    border-color: #a78bfa;
    color: #ffffff;
    font-weight: 600;
}
QToolButton[accent="purple"]:hover {
    background-color: #5b21b6;
}

QPushButton {
    background-color: #232d3e;
    color: #e2e8f0;
    border: 1px solid #35435b;
    border-radius: 6px;
    padding: 6px 12px;
    font-weight: 500;
}
QPushButton:hover {
    background-color: #2d3b52;
    border-color: #38bdf8;
    color: #ffffff;
}
QPushButton:pressed {
    background-color: #0369a1;
}
QPushButton:disabled {
    background-color: #191f29;
    color: #64748b;
    border-color: #242d3b;
}
QPushButton[accent="primary"] {
    background-color: #0284c7;
    border-color: #38bdf8;
    color: #ffffff;
    font-weight: 600;
}
QPushButton[accent="primary"]:hover {
    background-color: #0369a1;
}
QPushButton[accent="success"] {
    background-color: #059669;
    border-color: #34d399;
    color: #ffffff;
    font-weight: 600;
}
QPushButton[accent="success"]:hover {
    background-color: #047857;
}
QPushButton[accent="purple"] {
    background-color: #6d28d9;
    border-color: #a78bfa;
    color: #ffffff;
    font-weight: 600;
}
QPushButton[accent="purple"]:hover {
    background-color: #5b21b6;
}
QPushButton[accent="danger"] {
    background-color: #991b1b;
    border-color: #f87171;
    color: #ffffff;
}
QPushButton[accent="danger"]:hover {
    background-color: #b91c1c;
}

QTabWidget::pane {
    border: 1px solid #283244;
    border-radius: 6px;
    background-color: #171d26;
    top: -1px;
}
QTabBar::tab {
    background-color: #131820;
    color: #94a3b8;
    border: 1px solid #283244;
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 7px 14px;
    margin-right: 2px;
    font-weight: 500;
}
QTabBar::tab:selected {
    background-color: #171d26;
    color: #38bdf8;
    border-color: #38bdf8;
    font-weight: 600;
}
QTabBar::tab:hover:!selected {
    background-color: #1f2634;
    color: #e2e8f0;
}

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background-color: #0f141c;
    color: #f1f5f9;
    border: 1px solid #334155;
    border-radius: 5px;
    padding: 4px 8px;
    min-height: 22px;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
    border-color: #38bdf8;
}
QComboBox::drop-down {
    border: none;
    width: 20px;
}
QComboBox QAbstractItemView {
    background-color: #1a212d;
    color: #e2e8f0;
    selection-background-color: #0284c7;
    border: 1px solid #334155;
}

QTableWidget, QListWidget {
    background-color: #0f141b;
    alternate-background-color: #161d27;
    color: #e2e8f0;
    gridline-color: #242e3e;
    border: 1px solid #2a3446;
    border-radius: 6px;
    selection-background-color: #0369a1;
    selection-color: #ffffff;
}
QHeaderView::section {
    background-color: #1d2534;
    color: #cbd5e1;
    border: none;
    border-right: 1px solid #2d384c;
    border-bottom: 1px solid #2d384c;
    padding: 5px 7px;
    font-weight: 600;
}

QGroupBox {
    background-color: #1b222e;
    border: 1px solid #2c374b;
    border-radius: 8px;
    margin-top: 12px;
    padding: 12px 10px 10px 10px;
    font-weight: 600;
    color: #7dd3fc;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 6px;
}

QCheckBox {
    spacing: 8px;
    color: #e2e8f0;
}
QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid #475569;
    background-color: #0f141c;
}
QCheckBox::indicator:checked {
    background-color: #0284c7;
    border-color: #38bdf8;
}
QCheckBox::indicator:hover {
    border-color: #38bdf8;
}

QStatusBar {
    background-color: #0e1218;
    color: #cbd5e1;
    border-top: 1px solid #242d3c;
}
QStatusBar QLabel {
    padding: 2px 8px;
}

QSplitter::handle {
    background-color: #202836;
    width: 4px;
    height: 4px;
}
QSplitter::handle:hover {
    background-color: #38bdf8;
}

QToolTip {
    background-color: #0f172a;
    color: #f8fafc;
    border: 1px solid #38bdf8;
    padding: 5px 9px;
    border-radius: 5px;
}

QScrollBar:vertical, QScrollBar:horizontal {
    background: #121720;
    border: none;
    width: 10px;
    height: 10px;
}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {
    background: #334155;
    border-radius: 5px;
    min-height: 24px;
    min-width: 24px;
}
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {
    background: #475569;
}
QScrollBar::add-line, QScrollBar::sub-line {
    width: 0px;
    height: 0px;
}
"""
