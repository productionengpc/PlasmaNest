"""DXF import dialog with zoomable interactive preview, Z-face/layer filter, contour face selector, and repairs."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Dict, List, Optional, Set

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPainterPathStroker, QPen, QWheelEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGraphicsPathItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from app.ui.workspace import primitives_to_qpath
from core.dxf_io.importer import (
    UNIT_TO_MM,
    DxfFaceSummary,
    filter_part_contours,
    import_dxf,
    inspect_dxf_faces,
    repair_part,
    select_face_contour_ids,
)
from core.models import Contour, ContourRole, SourcePart


class _ClickableContourItem(QGraphicsPathItem):
    """Contour path item with widened hit shape so thin lines are easy to click on preview."""

    def __init__(self, contour_id: str, path: QPainterPath, pen: QPen):
        super().__init__(path)
        self.contour_id = contour_id
        self.setPen(pen)

    def shape(self) -> QPainterPath:
        stroker = QPainterPathStroker()
        stroker.setWidth(max(4.0, self.path().boundingRect().width() * 0.02))
        return stroker.createStroke(self.path())


class _InteractivePreviewView(QGraphicsView):
    contourClicked = Signal(str)

    def wheelEvent(self, event: QWheelEvent) -> None:
        factor = 1.15 if event.angleDelta().y() > 0 else 1.0 / 1.15
        self.scale(factor, factor)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            for item in self.items(pos):
                if isinstance(item, _ClickableContourItem):
                    self.contourClicked.emit(item.contour_id)
                    event.accept()
                    return
        super().mousePressEvent(event)


def _describe_contour(idx: int, c: Contour) -> str:
    x0, y0, x1, y1 = c.bbox()
    w = max(0.0, x1 - x0)
    h = max(0.0, y1 - y0)
    kind = "Outer" if c.role == ContourRole.EXTERNAL else "Hole"
    state = "Closed" if c.closed else "Open"
    return f"#{idx + 1}  {kind} ({state}) — {w:.1f} × {h:.1f} mm  ({len(c.primitives)} segs)"


class ImportPreviewDialog(QDialog):
    """Preview DXF geometry, select a single Z-face/layer/contours to keep, and run optional repairs before adding."""

    def __init__(self, dxf_path: str | Path, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Import DXF — {Path(dxf_path).name}")
        self.resize(920, 620)
        self._path = Path(dxf_path)
        self._base_part: Optional[SourcePart] = None
        self.part: Optional[SourcePart] = None
        self._face_summary: Optional[DxfFaceSummary] = None
        self._kept_ids: Set[str] = set()
        self._highlighted_cid: Optional[str] = None
        self._contour_items: Dict[str, _ClickableContourItem] = {}
        self._syncing_list = False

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
        self.unit_combo.currentTextChanged.connect(self._on_unit_changed)

        self.face_lbl = QLabel("Face / Z-Plane:")
        self.face_combo = QComboBox()
        self.face_combo.setToolTip("When a DXF has top & bottom faces on different Z planes, select ONE face only")
        self.face_combo.currentIndexChanged.connect(self._reload_preview)

        self.layer_lbl = QLabel("DXF Layer:")
        self.layer_combo = QComboBox()
        self.layer_combo.setToolTip("Filter entities to a single DXF layer if top/bottom faces are on separate layers")
        self.layer_combo.currentIndexChanged.connect(self._reload_preview)

        form.addRow("Part Name:", self.name_edit)
        form.addRow("Quantity:", self.qty_spin)
        form.addRow("Fallback Unit (if $INSUNITS missing):", self.unit_combo)
        form.addRow(self.face_lbl, self.face_combo)
        form.addRow(self.layer_lbl, self.layer_combo)
        layout.addLayout(form)

        # Banner shown when multiple faces / outer contours are detected
        self.face_notice_lbl = QLabel()
        self.face_notice_lbl.setWordWrap(True)
        self.face_notice_lbl.setStyleSheet(
            "background-color: #2b210d; color: #fcd34d; border: 1px solid #d97706; "
            "border-radius: 5px; padding: 6px 10px; font-weight: 600;"
        )
        self.face_notice_lbl.setVisible(False)
        layout.addWidget(self.face_notice_lbl)

        # Center: clickable preview canvas + contour selector & issues
        mid = QHBoxLayout()
        self.scene = QGraphicsScene(self)
        self.view = _InteractivePreviewView(self.scene)
        self.view.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.view.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.view.setBackgroundBrush(QBrush(QColor(18, 22, 28)))
        self.view.setToolTip("Scroll wheel to zoom • Click any contour to include/exclude it")
        self.view.contourClicked.connect(self._on_preview_contour_clicked)
        mid.addWidget(self.view, stretch=3)

        right = QVBoxLayout()
        self.metrics_label = QLabel()
        self.metrics_label.setWordWrap(True)
        right.addWidget(self.metrics_label)

        lbl_cnt = QLabel("<b>Select Face / Contours to Keep</b> (click contour on preview or toggle below):")
        lbl_cnt.setWordWrap(True)
        right.addWidget(lbl_cnt)

        self.contours_list = QListWidget()
        self.contours_list.itemChanged.connect(self._on_contour_item_changed)
        self.contours_list.currentRowChanged.connect(self._on_contour_row_changed)
        right.addWidget(self.contours_list, stretch=2)

        face_btn_row = QHBoxLayout()
        self.btn_keep_face = QPushButton("Keep Selected Face Only")
        self.btn_keep_face.setProperty("accent", "primary")
        self.btn_keep_face.setToolTip("Keep only the highlighted face contour and holes inside it; exclude all other faces")
        self.btn_keep_face.clicked.connect(self._on_keep_selected_face_only)

        self.btn_sel_all = QPushButton("All")
        self.btn_sel_all.setToolTip("Check all contours")
        self.btn_sel_all.clicked.connect(self._on_select_all_contours)

        self.btn_closed_only = QPushButton("Closed Only")
        self.btn_closed_only.setToolTip("Keep only closed contours (uncheck open stray lines)")
        self.btn_closed_only.clicked.connect(self._on_select_closed_only)

        face_btn_row.addWidget(self.btn_keep_face, 1)
        face_btn_row.addWidget(self.btn_sel_all)
        face_btn_row.addWidget(self.btn_closed_only)
        right.addLayout(face_btn_row)

        lbl_iss = QLabel("<b>Validation Issues:</b>")
        right.addWidget(lbl_iss)
        self.issues_list = QListWidget()
        self.issues_list.setMaximumHeight(110)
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
            ok_btn.setText("Add Selected Face to Job")
            ok_btn.setProperty("accent", "primary")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._populate_face_and_layer_filters()
        self._reload_preview()

    def _populate_face_and_layer_filters(self) -> None:
        self._face_summary = inspect_dxf_faces(self._path, fallback_unit=self.unit_combo.currentText())
        summary = self._face_summary

        self.face_combo.blockSignals(True)
        self.face_combo.clear()
        has_multi_z = len(summary.z_planes) >= 2
        if has_multi_z:
            # Default to index 0 (Top Face ONLY) so top & bottom faces are never mixed by default
            for zp in summary.z_planes:
                self.face_combo.addItem(zp.label, zp.z_mm)
            self.face_combo.addItem(f"All Z Planes Combined ({sum(z.entity_count for z in summary.z_planes)} entities)", None)
        else:
            self.face_combo.addItem("Single Plane (All)", None)
        self.face_combo.blockSignals(False)
        self.face_lbl.setVisible(has_multi_z)
        self.face_combo.setVisible(has_multi_z)

        self.layer_combo.blockSignals(True)
        self.layer_combo.clear()
        has_multi_layers = len(summary.layers) >= 2
        self.layer_combo.addItem("All Layers", None)
        if has_multi_layers:
            for lname, cnt in summary.layers:
                self.layer_combo.addItem(f"{lname} ({cnt} entities)", lname)
        self.layer_combo.blockSignals(False)
        self.layer_lbl.setVisible(has_multi_layers)
        self.layer_combo.setVisible(has_multi_layers)

    def _on_unit_changed(self) -> None:
        self._populate_face_and_layer_filters()
        self._reload_preview()

    def _reload_preview(self) -> None:
        z_level = self.face_combo.currentData() if not self.face_combo.isHidden() else None
        layer_filter = self.layer_combo.currentData() if not self.layer_combo.isHidden() else None
        self._base_part = import_dxf(
            self._path,
            fallback_unit=self.unit_combo.currentText(),
            part_name=self.name_edit.text().strip() or self._path.stem,
            z_level=z_level,
            layer_filter=layer_filter,
        )
        self.unit_combo.setEnabled(self._base_part.unit_was_missing)
        self._kept_ids = {c.id for c in self._base_part.contours}
        self._highlighted_cid = self._base_part.contours[0].id if self._base_part.contours else None
        self._rebuild_filtered_part()
        self._populate_contours_list()
        self._refresh_ui(fit_view=True)

    def _rebuild_filtered_part(self) -> None:
        if self._base_part is None:
            self.part = None
            return
        candidate = copy.deepcopy(self._base_part)
        if len(self._kept_ids) < len(candidate.contours):
            filter_part_contours(candidate, list(self._kept_ids), update_untouched=True)
        self.part = candidate

    def _populate_contours_list(self) -> None:
        self._syncing_list = True
        self.contours_list.blockSignals(True)
        try:
            self.contours_list.clear()
            if self._base_part is None:
                return
            for idx, c in enumerate(self._base_part.contours):
                item = QListWidgetItem(_describe_contour(idx, c))
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if c.id in self._kept_ids else Qt.CheckState.Unchecked)
                item.setData(Qt.ItemDataRole.UserRole, c.id)
                self.contours_list.addItem(item)
            if self.contours_list.count() > 0:
                self.contours_list.setCurrentRow(0)
        finally:
            self.contours_list.blockSignals(False)
            self._syncing_list = False

    def _on_contour_item_changed(self, item: QListWidgetItem) -> None:
        if self._syncing_list:
            return
        cid = item.data(Qt.ItemDataRole.UserRole)
        if not cid:
            return
        if item.checkState() == Qt.CheckState.Checked:
            self._kept_ids.add(cid)
        else:
            self._kept_ids.discard(cid)
        self._highlighted_cid = cid
        self._rebuild_filtered_part()
        self._refresh_ui(fit_view=False)

    def _on_contour_row_changed(self, row: int) -> None:
        if self._syncing_list or row < 0:
            return
        item = self.contours_list.item(row)
        if item is not None:
            self._highlighted_cid = item.data(Qt.ItemDataRole.UserRole)
            self._refresh_scene(fit_view=False)

    def _on_preview_contour_clicked(self, cid: str) -> None:
        self._highlighted_cid = cid
        for row in range(self.contours_list.count()):
            it = self.contours_list.item(row)
            if it is not None and it.data(Qt.ItemDataRole.UserRole) == cid:
                new_state = (
                    Qt.CheckState.Unchecked
                    if it.checkState() == Qt.CheckState.Checked
                    else Qt.CheckState.Checked
                )
                self.contours_list.setCurrentRow(row)
                it.setCheckState(new_state)
                break

    def _on_keep_selected_face_only(self) -> None:
        if self._base_part is None or not self._highlighted_cid:
            return
        kept = set(select_face_contour_ids(self._base_part.contours, self._highlighted_cid))
        if not kept:
            return
        self._kept_ids = kept
        self._sync_check_states()
        self._rebuild_filtered_part()
        self._refresh_ui(fit_view=False)

    def _on_select_all_contours(self) -> None:
        if self._base_part is None:
            return
        self._kept_ids = {c.id for c in self._base_part.contours}
        self._sync_check_states()
        self._rebuild_filtered_part()
        self._refresh_ui(fit_view=False)

    def _on_select_closed_only(self) -> None:
        if self._base_part is None:
            return
        self._kept_ids = {c.id for c in self._base_part.contours if c.closed}
        self._sync_check_states()
        self._rebuild_filtered_part()
        self._refresh_ui(fit_view=False)

    def _sync_check_states(self) -> None:
        self._syncing_list = True
        self.contours_list.blockSignals(True)
        try:
            for row in range(self.contours_list.count()):
                it = self.contours_list.item(row)
                if it is not None:
                    cid = it.data(Qt.ItemDataRole.UserRole)
                    it.setCheckState(Qt.CheckState.Checked if cid in self._kept_ids else Qt.CheckState.Unchecked)
        finally:
            self.contours_list.blockSignals(False)
            self._syncing_list = False

    def _run_repair(self, actions) -> None:
        if self.part is None:
            return
        # Apply repair to the currently kept contours and update base view
        repaired = copy.deepcopy(self.part)
        repair_part(repaired, actions)
        self._base_part = repaired
        self._kept_ids = {c.id for c in repaired.contours}
        self._highlighted_cid = repaired.contours[0].id if repaired.contours else None
        self._rebuild_filtered_part()
        self._populate_contours_list()
        self._refresh_ui(fit_view=False)
        QMessageBox.information(
            self,
            "Repair Applied",
            f"Repair complete for '{self.part.name}'.\nCurrent status: {self.part.validation_status.upper()}",
        )

    def _refresh_scene(self, fit_view: bool = False) -> None:
        self.scene.clear()
        self._contour_items.clear()
        if self._base_part is None:
            return
        for c in self._base_part.contours:
            is_kept = c.id in self._kept_ids
            is_hl = c.id == self._highlighted_cid
            if is_hl and is_kept:
                pen = QPen(QColor(250, 204, 21), 2.8)
            elif is_hl and not is_kept:
                pen = QPen(QColor(250, 204, 21, 170), 2.2, Qt.PenStyle.DashLine)
            elif is_kept:
                col = QColor(0, 210, 255) if c.role == ContourRole.EXTERNAL else QColor(255, 180, 60)
                pen = QPen(col, 1.8)
            else:
                pen = QPen(QColor(100, 116, 139, 110), 1.2, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            item = _ClickableContourItem(c.id, primitives_to_qpath(c.primitives), pen)
            item.setZValue(20 if is_hl else (10 if is_kept else 2))
            self.scene.addItem(item)
            self._contour_items[c.id] = item
        if fit_view:
            rect = self.scene.itemsBoundingRect().adjusted(-10, -10, 10, 10)
            if not rect.isNull():
                self.view.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)

    def _refresh_ui(self, fit_view: bool = False) -> None:
        assert self.part is not None and self._base_part is not None
        self._refresh_scene(fit_view=fit_view)

        p = self.part
        summary = self._face_summary
        notices: List[str] = []
        if summary and len(summary.z_planes) >= 2:
            cur_z = self.face_combo.currentData()
            if cur_z is not None:
                extra = (
                    f" ({summary.connecting_edge_count} vertical connecting edges excluded)"
                    if summary.connecting_edge_count > 0
                    else ""
                )
                notices.append(
                    f"Multi-face 3D DXF detected ({len(summary.z_planes)} Z planes): "
                    f"showing {self.face_combo.currentText()} only{extra}."
                )
            else:
                notices.append(
                    f"Warning: All {len(summary.z_planes)} Z faces are combined — pick Top Face or Bottom Face above to export one face only."
                )
        outer_count = sum(1 for c in p.contours if c.role == ContourRole.EXTERNAL and c.closed)
        if outer_count >= 2:
            notices.append(
                f"{outer_count} separate outer contours are currently checked. "
                "If this part has different Top & Bottom faces, click the unwanted face on the preview "
                "(or select your face and click 'Keep Selected Face Only')."
            )
        self.face_notice_lbl.setVisible(bool(notices))
        self.face_notice_lbl.setText(" ".join(notices))

        st = p.validation_status.upper()
        st_color = "#34d399" if st == "VALID" else ("#fbbf24" if st == "WARNING" else "#f87171")
        self.metrics_label.setText(
            f"<b>Size:</b> {p.width:.2f} × {p.height:.2f} mm<br>"
            f"<b>Net Area:</b> {p.net_area:.1f} mm² &nbsp;|&nbsp; <b>Perimeter:</b> {p.perimeter:.1f} mm<br>"
            f"<b>Kept Contours:</b> {len(p.contours)} / {len(self._base_part.contours)} &nbsp;|&nbsp; "
            f"<b>Unit:</b> {p.unit_source}"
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
        if self.part is None or not self.part.contours:
            QMessageBox.warning(
                self,
                "No Contours Selected",
                "Select at least one contour/face to keep before adding this part to the job.",
            )
            return
        self.part.name = self.name_edit.text().strip() or self._path.stem
        self.part.quantity = self.qty_spin.value()
        self.accept()


class PartFaceSelectDialog(QDialog):
    """Allow filtering contours/faces on an already-imported SourcePart (restoring from untouched_contours)."""

    def __init__(self, part: SourcePart, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Select Face / Contours — {part.name}")
        self.resize(840, 540)
        # Use untouched_contours if available so user can also re-enable previously unchecked contours
        source_contours = part.untouched_contours if part.untouched_contours else part.contours
        self._all_contours: List[Contour] = copy.deepcopy(source_contours)
        current_ids = {c.id for c in part.contours}
        self._kept_ids: Set[str] = {c.id for c in self._all_contours if c.id in current_ids} or {
            c.id for c in self._all_contours
        }
        self._highlighted_cid: Optional[str] = self._all_contours[0].id if self._all_contours else None
        self._syncing = False
        self.selected_contour_ids: Optional[List[str]] = None

        layout = QVBoxLayout(self)
        tip = QLabel(
            "Check ONLY the contours belonging to the face you want to cut & export "
            "(click any contour on the preview to toggle it, or select a face and click <b>Keep Selected Face Only</b>)."
        )
        tip.setWordWrap(True)
        layout.addWidget(tip)

        mid = QHBoxLayout()
        self.scene = QGraphicsScene(self)
        self.view = _InteractivePreviewView(self.scene)
        self.view.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.view.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.view.setBackgroundBrush(QBrush(QColor(18, 22, 28)))
        self.view.contourClicked.connect(self._on_canvas_clicked)
        mid.addWidget(self.view, stretch=3)

        right = QVBoxLayout()
        self.contours_list = QListWidget()
        self.contours_list.itemChanged.connect(self._on_item_changed)
        self.contours_list.currentRowChanged.connect(self._on_row_changed)
        right.addWidget(self.contours_list, 1)

        btn_row = QHBoxLayout()
        btn_face = QPushButton("Keep Selected Face Only")
        btn_face.setProperty("accent", "primary")
        btn_face.clicked.connect(self._on_keep_face)
        btn_all = QPushButton("Select All")
        btn_all.clicked.connect(self._on_select_all)
        btn_row.addWidget(btn_face, 1)
        btn_row.addWidget(btn_all)
        right.addLayout(btn_row)
        mid.addLayout(right, stretch=2)
        layout.addLayout(mid, 1)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok_btn = btns.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setText("Apply Selected Face")
            ok_btn.setProperty("accent", "primary")
        btns.accepted.connect(self._on_accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

        self._populate_list()
        self._render(fit=True)

    def _populate_list(self) -> None:
        self._syncing = True
        self.contours_list.blockSignals(True)
        try:
            self.contours_list.clear()
            for idx, c in enumerate(self._all_contours):
                it = QListWidgetItem(_describe_contour(idx, c))
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(Qt.CheckState.Checked if c.id in self._kept_ids else Qt.CheckState.Unchecked)
                it.setData(Qt.ItemDataRole.UserRole, c.id)
                self.contours_list.addItem(it)
            if self.contours_list.count() > 0:
                self.contours_list.setCurrentRow(0)
        finally:
            self.contours_list.blockSignals(False)
            self._syncing = False

    def _on_item_changed(self, it: QListWidgetItem) -> None:
        if self._syncing:
            return
        cid = it.data(Qt.ItemDataRole.UserRole)
        if it.checkState() == Qt.CheckState.Checked:
            self._kept_ids.add(cid)
        else:
            self._kept_ids.discard(cid)
        self._highlighted_cid = cid
        self._render(fit=False)

    def _on_row_changed(self, row: int) -> None:
        if self._syncing or row < 0:
            return
        it = self.contours_list.item(row)
        if it is not None:
            self._highlighted_cid = it.data(Qt.ItemDataRole.UserRole)
            self._render(fit=False)

    def _on_canvas_clicked(self, cid: str) -> None:
        self._highlighted_cid = cid
        for row in range(self.contours_list.count()):
            it = self.contours_list.item(row)
            if it is not None and it.data(Qt.ItemDataRole.UserRole) == cid:
                self.contours_list.setCurrentRow(row)
                it.setCheckState(
                    Qt.CheckState.Unchecked if it.checkState() == Qt.CheckState.Checked else Qt.CheckState.Checked
                )
                break

    def _on_keep_face(self) -> None:
        if not self._highlighted_cid:
            return
        kept = set(select_face_contour_ids(self._all_contours, self._highlighted_cid))
        if kept:
            self._kept_ids = kept
            self._sync_checks()
            self._render(fit=False)

    def _on_select_all(self) -> None:
        self._kept_ids = {c.id for c in self._all_contours}
        self._sync_checks()
        self._render(fit=False)

    def _sync_checks(self) -> None:
        self._syncing = True
        self.contours_list.blockSignals(True)
        try:
            for row in range(self.contours_list.count()):
                it = self.contours_list.item(row)
                if it is not None:
                    cid = it.data(Qt.ItemDataRole.UserRole)
                    it.setCheckState(Qt.CheckState.Checked if cid in self._kept_ids else Qt.CheckState.Unchecked)
        finally:
            self.contours_list.blockSignals(False)
            self._syncing = False

    def _render(self, fit: bool = False) -> None:
        self.scene.clear()
        for c in self._all_contours:
            is_kept = c.id in self._kept_ids
            is_hl = c.id == self._highlighted_cid
            if is_hl and is_kept:
                pen = QPen(QColor(250, 204, 21), 2.8)
            elif is_hl and not is_kept:
                pen = QPen(QColor(250, 204, 21, 170), 2.2, Qt.PenStyle.DashLine)
            elif is_kept:
                col = QColor(0, 210, 255) if c.role == ContourRole.EXTERNAL else QColor(255, 180, 60)
                pen = QPen(col, 1.8)
            else:
                pen = QPen(QColor(100, 116, 139, 110), 1.2, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            item = _ClickableContourItem(c.id, primitives_to_qpath(c.primitives), pen)
            item.setZValue(20 if is_hl else (10 if is_kept else 2))
            self.scene.addItem(item)
        if fit:
            rect = self.scene.itemsBoundingRect().adjusted(-10, -10, 10, 10)
            if not rect.isNull():
                self.view.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)

    def _on_accept(self) -> None:
        if not self._kept_ids:
            QMessageBox.warning(self, "No Contours Selected", "Select at least one contour to keep.")
            return
        self.selected_contour_ids = [c.id for c in self._all_contours if c.id in self._kept_ids]
        self.accept()
