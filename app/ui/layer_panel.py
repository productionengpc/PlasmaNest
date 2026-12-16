"""Per-instance Layer Panel widget with search, filter, visibility, lock, color, isolate, rename, zoom, delete."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.layers import (
    delete_instance,
    instance_entity_count,
    isolate_instance,
    rename_instance_layer,
    set_instance_color,
    set_instance_locked,
    set_instance_visibility,
    show_all_instances,
)
from core.models import Job


class LayerPanel(QWidget):
    """Displays one row per PartInstance layer and acts on the whole instance via its UUID."""

    layersChanged = Signal()
    selectInstanceRequested = Signal(str)
    zoomInstanceRequested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._job: Optional[Job] = None

        layout = QVBoxLayout(self)

        # Search and filter bar
        bar = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search layer or part...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self.refresh)
        self.filter_combo = QComboBox()
        self.filter_combo.addItems(["All", "Visible", "Hidden", "Locked"])
        self.filter_combo.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.search_edit, 2)
        bar.addWidget(self.filter_combo, 1)
        layout.addLayout(bar)

        # Table: Layer, Vis, Lock, Color, Part, Inst #, Entities
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["Layer", "Vis", "Lock", "Color", "Part", "#", "Entities"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.cellDoubleClicked.connect(self._on_cell_double_clicked)
        layout.addWidget(self.table, 1)

        # Action buttons
        r1 = QHBoxLayout()
        btn_iso = QPushButton("Isolate")
        btn_iso.setToolTip("Show only the selected instance layer")
        btn_all = QPushButton("Show All")
        btn_all.setToolTip("Make all instance layers visible")
        btn_ren = QPushButton("Rename...")
        btn_ren.setToolTip("Rename the selected layer")
        btn_col = QPushButton("Color...")
        btn_col.setToolTip("Pick a new color for the selected layer")
        btn_iso.clicked.connect(self._on_isolate)
        btn_all.clicked.connect(self._on_show_all)
        btn_ren.clicked.connect(self._on_rename)
        btn_col.clicked.connect(self._on_color)
        for b in (btn_iso, btn_all, btn_ren, btn_col):
            r1.addWidget(b)
        layout.addLayout(r1)

        r2 = QHBoxLayout()
        btn_sel = QPushButton("Select")
        btn_sel.setToolTip("Select this instance on the sheet")
        btn_zoom = QPushButton("Zoom To")
        btn_zoom.setToolTip("Zoom canvas to this instance (or double-click row)")
        btn_del = QPushButton("Delete")
        btn_del.setProperty("accent", "danger")
        btn_del.setToolTip("Delete the selected instance from the job")
        btn_sel.clicked.connect(self._on_select)
        btn_zoom.clicked.connect(self._on_zoom)
        btn_del.clicked.connect(self._on_delete)
        for b in (btn_sel, btn_zoom, btn_del):
            r2.addWidget(b)
        layout.addLayout(r2)

    def set_job(self, job: Job) -> None:
        self._job = job
        self.refresh()

    def _selected_instance_id(self) -> Optional[str]:
        row = self.table.currentRow()
        if row < 0:
            return None
        it = self.table.item(row, 0)
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def select_instance_row(self, instance_id: str) -> None:
        """Highlight and scroll to the row matching `instance_id` without re-triggering signals."""
        self.table.blockSignals(True)
        try:
            for r in range(self.table.rowCount()):
                it = self.table.item(r, 0)
                if it and it.data(Qt.ItemDataRole.UserRole) == instance_id:
                    self.table.selectRow(r)
                    self.table.scrollToItem(it)
                    return
            self.table.clearSelection()
        finally:
            self.table.blockSignals(False)

    def refresh(self) -> None:
        if self._job is None:
            return
        query = self.search_edit.text().strip().lower()
        filt = self.filter_combo.currentText()

        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for inst in sorted(
            self._job.instances.values(),
            key=lambda i: (self._job.layers[i.layer_id].name if i.layer_id in self._job.layers else ""),
        ):
            layer = self._job.layers.get(inst.layer_id)
            part = self._job.parts.get(inst.source_part_id)
            if layer is None or part is None:
                continue
            if query and query not in layer.name.lower() and query not in part.name.lower():
                continue
            if filt == "Visible" and not layer.visible:
                continue
            if filt == "Hidden" and layer.visible:
                continue
            if filt == "Locked" and not layer.locked:
                continue

            r = self.table.rowCount()
            self.table.insertRow(r)

            it_name = QTableWidgetItem(layer.name)
            it_name.setData(Qt.ItemDataRole.UserRole, inst.id)
            it_name.setFlags(it_name.flags() & ~Qt.ItemFlag.ItemIsEditable)
            it_name.setToolTip("Double-click to zoom to this instance")
            self.table.setItem(r, 0, it_name)

            it_vis = QTableWidgetItem()
            it_vis.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            it_vis.setCheckState(Qt.CheckState.Checked if layer.visible else Qt.CheckState.Unchecked)
            self.table.setItem(r, 1, it_vis)

            it_lock = QTableWidgetItem()
            it_lock.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            it_lock.setCheckState(Qt.CheckState.Checked if layer.locked else Qt.CheckState.Unchecked)
            self.table.setItem(r, 2, it_lock)

            it_col = QTableWidgetItem("")
            it_col.setBackground(QColor(*layer.color_rgb))
            it_col.setFlags(it_col.flags() & ~Qt.ItemFlag.ItemIsEditable)
            it_col.setToolTip("Double-click to change layer color")
            self.table.setItem(r, 3, it_col)

            for col, text in [(4, part.name), (5, str(inst.instance_number)), (6, str(instance_entity_count(inst)))]:
                it = QTableWidgetItem(text)
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(r, col, it)

        self.table.blockSignals(False)

    def _on_cell_double_clicked(self, row: int, col: int) -> None:
        it = self.table.item(row, 0)
        if not it:
            return
        iid = it.data(Qt.ItemDataRole.UserRole)
        if not iid:
            return
        if col == 3:
            self._on_color()
        elif col not in (1, 2):
            self.selectInstanceRequested.emit(iid)
            self.zoomInstanceRequested.emit(iid)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._job is None:
            return
        row = item.row()
        name_item = self.table.item(row, 0)
        if not name_item:
            return
        iid = name_item.data(Qt.ItemDataRole.UserRole)
        if item.column() == 1:
            set_instance_visibility(self._job, iid, item.checkState() == Qt.CheckState.Checked)
            self.layersChanged.emit()
        elif item.column() == 2:
            set_instance_locked(self._job, iid, item.checkState() == Qt.CheckState.Checked)
            self.layersChanged.emit()

    def _on_isolate(self) -> None:
        iid = self._selected_instance_id()
        if not iid:
            QMessageBox.information(self, "Isolate Layer", "Select a layer row first.")
            return
        if self._job:
            isolate_instance(self._job, iid)
            self.refresh()
            self.layersChanged.emit()

    def _on_show_all(self) -> None:
        if self._job:
            show_all_instances(self._job)
            self.refresh()
            self.layersChanged.emit()

    def _on_rename(self) -> None:
        iid = self._selected_instance_id()
        if not (self._job and iid):
            QMessageBox.information(self, "Rename Layer", "Select a layer row first.")
            return
        layer = self._job.get_layer_for_instance(iid)
        text, ok = QInputDialog.getText(self, "Rename Layer", "New layer name:", text=layer.name if layer else "")
        if ok and text.strip():
            rename_instance_layer(self._job, iid, text.strip())
            self.refresh()
            self.layersChanged.emit()

    def _on_color(self) -> None:
        iid = self._selected_instance_id()
        if not (self._job and iid):
            QMessageBox.information(self, "Layer Color", "Select a layer row first.")
            return
        layer = self._job.get_layer_for_instance(iid)
        init = QColor(*layer.color_rgb) if layer else QColor(0, 200, 255)
        col = QColorDialog.getColor(init, self, "Select Layer Color")
        if col.isValid():
            set_instance_color(self._job, iid, (col.red(), col.green(), col.blue()))
            self.refresh()
            self.layersChanged.emit()

    def _on_select(self) -> None:
        iid = self._selected_instance_id()
        if iid:
            self.selectInstanceRequested.emit(iid)
        else:
            QMessageBox.information(self, "Select Instance", "Select a layer row first.")

    def _on_zoom(self) -> None:
        iid = self._selected_instance_id()
        if iid:
            self.zoomInstanceRequested.emit(iid)
        else:
            QMessageBox.information(self, "Zoom To", "Select a layer row first.")

    def _on_delete(self) -> None:
        iid = self._selected_instance_id()
        if not (self._job and iid):
            QMessageBox.information(self, "Delete Instance", "Select a layer row first.")
            return
        layer = self._job.get_layer_for_instance(iid)
        lname = layer.name if layer else iid
        ans = QMessageBox.question(
            self,
            "Delete Instance",
            f"Delete instance on layer '{lname}' from the job?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            delete_instance(self._job, iid)
            self.refresh()
            self.layersChanged.emit()
