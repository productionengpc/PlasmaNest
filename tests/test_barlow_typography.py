"""Tests enforcing bundled Barlow typography across Qt UI, CAD canvas labels, and PDF reports."""

from __future__ import annotations

import os
from pathlib import Path

from core.models import Job
from core.reports import build_job_report, export_report_pdf


def test_barlow_ttf_assets_bundled() -> None:
    fonts_dir = Path(__file__).resolve().parent.parent / "assets" / "fonts"
    expected = [
        "Barlow-Regular.ttf",
        "Barlow-Medium.ttf",
        "Barlow-SemiBold.ttf",
        "Barlow-Bold.ttf",
        "Barlow-Italic.ttf",
        "OFL.txt",
    ]
    for name in expected:
        assert (fonts_dir / name).is_file(), f"Missing bundled Barlow font asset: {name}"


def test_barlow_enforced_in_theme_app_and_canvas(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtWidgets import QApplication, QGraphicsSimpleTextItem

    from app.ui.main_window import MainWindow
    from app.ui.theme import DARK_CAD_STYLESHEET, FONT_FAMILY, load_barlow_fonts

    assert FONT_FAMILY == "Barlow"
    assert 'font-family: "Barlow";' in DARK_CAD_STYLESHEET
    for forbidden in ("Segoe UI", "Inter", "Arial", "Helvetica"):
        assert forbidden not in DARK_CAD_STYLESHEET

    app = QApplication.instance() or QApplication([])
    load_barlow_fonts(app)
    assert app.font().family() == "Barlow"
    assert "Barlow" in QFontDatabase.families()

    win = MainWindow(job=Job(name="FontCheck"), recovery_dir=tmp_path / "rec")
    try:
        text_items = [
            it for it in win.workspace.scene().items()
            if isinstance(it, QGraphicsSimpleTextItem)
        ]
        assert len(text_items) > 0
        for item in text_items:
            assert item.font().family() == "Barlow"
    finally:
        win._mark_dirty(False)
        win.close()


def test_barlow_embedded_in_pdf_report(tmp_path: Path) -> None:
    job = Job(name="BarlowPDF")
    report = build_job_report(job)
    pdf_path = tmp_path / "job_card.pdf"
    export_report_pdf(report, pdf_path, job=job)
    raw = pdf_path.read_bytes()
    assert b"Barlow" in raw
