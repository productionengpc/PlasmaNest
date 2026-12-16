"""DXF import dialog with zoomable vector preview, missing-unit prompt, and user-triggered repair actions."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QWheelEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from app.ui.workspace import primitives_to_qpath
from core.dxf_io.importer import UNIT_TO_MM, import_dxf, repair_part
from core.models import ContourRole, SourcePart


class _ZoomablePreviewView(QGraphicsView):
    def wheelEvent(self, event: QWheelEvent) -> None:
        factor = 1.15 if event.angleDelta().y() > 0 else 1.0 / 1.15
        self.scale(factor, factor)


class ImportPreviewDialog(QDialog):
    """Preview DXF geometry, validation status, missing-unit selection, and optional user repairs before adding to job."""

    def __init__(self, dxf_path: str | Path, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Import DXF — {Path(dxf_path).name}")
        self.resize(800, 540)
        self._path = Path(dxf_path)
        self.part: Optional[SourcePart] = None

        layout = QVBoxLayout(self)

        # Top controls
        form = QFormLayout()
        self.name_edit = QLineEdit(self._path.stem)
        self.qty_spin = QSpinBox()
        self.qty_spin.setRange(1, 9999)
        self.qty_spin.setValue(1)
        self.unit_combo = QComboBox()
        for u in UNIT_TO_MM.keys():
            self.unit_combo.addItem(u)
        self.unit_combo.setCurrentText("mm")
        self.unit_combo.currentTextChanged.connect(self._reload_preview)

        form.addRow("Part Name:", self.name_edit)
        form.addRow("Quantity:", self.qty_spin)
        form.addRow("Fallback Unit (if $INSUNITS missing):", self.unit_combo)
        layout.addLayout(form)

        # Center: preview canvas + issues list
        mid = QHBoxLayout()
        self.scene = QGraphicsScene(self)
        self.view = _ZoomablePreviewView(self.scene)
        self.view.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.view.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.view.setBackgroundBrush(QBrush(QColor(18, 22, 28)))
        self.view.setToolTip("Scroll mouse wheel to zoom preview")
        mid.addWidget(self.view, stretch=3)

        right = QVBoxLayout()
        self.metrics_label = QLabel()
        self.metrics_label.setWordWrap(True)
        right.addWidget(self.metrics_label)

        self.issues_list = QListWidget()
        right.addWidget(self.issues_list, stretch=1)

        # Repair buttons (run only on user action)
        repair_row = QHBoxLayout()
        self.btn_repair_gaps = QPushButton("Close Small Gaps")
        self.btn_repair_dups = QPushButton("Remove Duplicates / Zero-Len")
        self.btn_repair_gaps.clicked.connect(lambda: self._run_repair(["close_small_gaps"]))
        self.btn_repair_dups.clicked.connect(lambda: self._run_repair(["remove_zero_length", "remove_duplicates"]))
        repair_row.addWidget(self.btn_repair_gaps)
        repair_row.addWidget(self.btn_repair_dups)
        right.addLayout(repair_row)
        mid.addLayout(right, stretch=2)
        layout.addLayout(mid, stretch=1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setText("Add Part to Job")
            ok_btn.setProperty("accent", "primary")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._reload_preview()

    def _reload_preview(self) -> None:
        self.part = import_dxf(
            self._path,
            fallback_unit=self.unit_combo.currentText(),
            part_name=self.name_edit.text().strip() or self._path.stem,
        )
        self.unit_combo.setEnabled(self.part.unit_was_missing)
        self._refresh_ui()

    def _run_repair(self, actions) -> None:
        if self.part is None:
            return
        repair_part(self.part, actions)
        self._refresh_ui()
        QMessageBox.information(
            self,
            "Repair Applied",
            f"Repair complete for '{self.part.name}'.\nCurrent status: {self.part.validation_status.upper()}",
        )

    def _refresh_ui(self) -> None:
        assert self.part is not None
        p = self.part
        self.scene.clear()
        for c in p.contours:
            color = QColor(0, 210, 255) if c.role == ContourRole.EXTERNAL else QColor(255, 180, 60)
            pen = QPen(color, 1.6)
            pen.setCosmetic(True)
            self.scene.addPath(primitives_to_qpath(c.primitives), pen)
        rect = self.scene.itemsBoundingRect().adjusted(-10, -10, 10, 10)
        if not rect.isNull():
            self.view.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)

        st = p.validation_status.upper()
        st_color = "#34d399" if st == "VALID" else ("#fbbf24" if st == "WARNING" else "#f87171")
        self.metrics_label.setText(
            f"<b>Size:</b> {p.width:.2f} × {p.height:.2f} mm<br>"
            f"<b>Net Area:</b> {p.net_area:.1f} mm² &nbsp;|&nbsp; <b>Perimeter:</b> {p.perimeter:.1f} mm<br>"
            f"<b>Contours:</b> {len(p.contours)} &nbsp;|&nbsp; <b>Unit:</b> {p.unit_source}"
            f"{' (missing in DXF)' if p.unit_was_missing else ''}<br>"
            f"<b>Status:</b> <span style='color:{st_color}; font-weight:700;'>{st}</span>"
        )
        self.issues_list.clear()
        if not p.validation_issues:
            self.issues_list.addItem("✓ No validation issues.")
        else:
            for issue in p.validation_issues:
                self.issues_list.addItem(f"[{issue.severity.value.upper()}] {issue.message}")

    def _on_accept(self) -> None:
        if self.part is not None:
            self.part.name = self.name_edit.text().strip() or self._path.stem
            self.part.quantity = self.qty_spin.value()
        self.accept()
