"""Desktop application entry point (with Windows PyInstaller freeze_support)."""

from __future__ import annotations

import multiprocessing
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from app.ui.main_window import MainWindow
from app.ui.theme import DARK_CAD_STYLESHEET, load_barlow_fonts


def main() -> int:
    multiprocessing.freeze_support()
    app = QApplication(sys.argv)
    app.setApplicationName("PlasmaNest")
    app.setStyle("Fusion")
    load_barlow_fonts(app)
    app.setStyleSheet(DARK_CAD_STYLESHEET)
    win = MainWindow()
    win.show()
    if "--smoke-test" in sys.argv:
        QTimer.singleShot(250, app.quit)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
