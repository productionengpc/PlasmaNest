"""Helper interactive dialogs: Keyboard Shortcuts Guide, Instance Transform Editor, and Quick Sheet Setup."""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Tuple

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.models import GeometryState, Job, PartInstance

SHEET_PRESETS: list[Tuple[str, float, float]] = [
    ("Standard 2500 × 1250 mm (2.5m × 1.25m)", 2500.0, 1250.0),
    ("Large 3000 × 1500 mm (3.0m × 1.5m)", 3000.0, 1500.0),
    ("Imperial 2440 × 1220 mm (8 × 4 ft)", 2440.0, 1220.0),
    ("Half Sheet 1250 × 1250 mm", 1250.0, 1250.0),
    ("Compact 1000 × 1000 mm", 1000.0, 1000.0),
]

SHORTCUT_REFERENCE: list[Tuple[str, str, str]] = [
    ("File", "Ctrl+N", "New Job"),
    ("File", "Ctrl+O", "Open Job (.nestjob)"),
    ("File", "Ctrl+S", "Save Job"),
    ("File", "Ctrl+Shift+S", "Save Job As..."),
    ("File", "Ctrl+I", "Import DXF Part(s) (or Drag & Drop DXF)"),
    ("File", "F2", "Rename Current Job"),
    ("File", "Ctrl+E", "Export Sheet DXFs & Job Card"),
    ("File", "Ctrl+Shift+E", "Export Reports Only (CSV / PDF)"),
    ("File", "Ctrl+Q", "Quit PlasmaNest"),
    ("Edit", "Ctrl+Z", "Undo"),
    ("Edit", "Ctrl+Y / Ctrl+Shift+Z", "Redo"),
    ("Edit", "Ctrl+A", "Select All Instances on Sheet"),
    ("Edit", "Esc", "Clear Selection / Cancel Rotate or Measure"),
    ("Edit", "R / Shift+R", "Rotate Selected +90° / -90°"),
    ("Edit", "Ctrl+R", "AutoCAD-style Rotate (Pick Part → Pick Center → Visual / Degrees)"),
    ("Edit", "Arrow Keys", "Nudge Selected Instance(s) by 1 mm"),
    ("Edit", "Shift + Arrow Keys", "Nudge Selected Instance(s) by 10 mm"),
    ("Edit", "L", "Toggle Lock / Unlock Selected Instance(s)"),
    ("Edit", "Ctrl+D", "Duplicate Selected Part"),
    ("Edit", "Delete", "Delete Selected Instance(s)"),
    ("Workflow", "Ctrl+Shift+L", "Choose Cutting Process (Laser / Plasma)"),
    ("Workflow", "F5", "Auto Nest Parts on Sheet"),
    ("Workflow", "F6", "Prepare Plasma (Kerf & Leads)"),
    ("Workflow", "F7", "Validate Sheet Placements"),
    ("Workflow", "K", "Toggle Kerf Compensation ON / OFF"),
    ("View", "F / Ctrl+0", "Fit Sheet to View"),
    ("View", "Ctrl++ / Ctrl+-", "Zoom In / Zoom Out"),
    ("View", "Mouse Wheel", "Zoom at Cursor"),
    ("View", "Middle Drag", "Pan Canvas"),
    ("View", "Right-Click Canvas", "Open Context Menu"),
    ("View", "Double-Click Part", "Edit Part Position & Rotation"),
    ("View", "G", "Toggle Grid"),
    ("View", "S", "Toggle Snap to Grid"),
    ("View", "M", "Toggle Measure Distance Tool"),
    ("View", "Tab", "Switch Nesting / Cutting View State"),
    ("View", "Space", "Play / Pause Cut Simulation"),
    ("View", "Ctrl+Shift+V", "Preview All Sheets Side-by-Side"),
    ("View", "PgUp / PgDn", "Previous / Next Sheet"),
    ("Help", "F1", "Show This Shortcuts & Quick Guide"),
]


class ShortcutsDialog(QDialog):
    """Interactive cheat-sheet dialog listing all keyboard shortcuts & mouse tips."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("PlasmaNest — Keyboard Shortcuts & Quick Guide")
        self.resize(620, 560)

        layout = QVBoxLayout(self)
        intro = QLabel(
            "<b>Quick Tips:</b> Drag &amp; drop "
            "<span style=\"font-family:'Barlow'; font-weight:600; color:#38bdf8;\">.dxf</span> or "
            "<span style=\"font-family:'Barlow'; font-weight:600; color:#38bdf8;\">.nestjob</span> files directly onto "
            "the window. Right-click any part or empty canvas for quick actions, or double-click a part to edit "
            "exact coordinates and rotation."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        table = QTableWidget(len(SHORTCUT_REFERENCE), 3)
        table.setHorizontalHeaderLabels(["Category", "Shortcut", "Action"])
        table.setAlternatingRowColors(True)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.verticalHeader().setVisible(False)
        for row, (cat, key, desc) in enumerate(SHORTCUT_REFERENCE):
            table.setItem(row, 0, QTableWidgetItem(cat))
            key_item = QTableWidgetItem(key)
            key_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            table.setItem(row, 1, key_item)
            table.setItem(row, 2, QTableWidgetItem(desc))
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(table, 1)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        btns.rejected.connect(self.accept)
        btns.accepted.connect(self.accept)
        layout.addWidget(btns)


class InstanceTransformDialog(QDialog):
    """Dialog to edit an instance's exact X, Y, Rotation, and Lock state."""

    def __init__(self, inst: PartInstance, layer_name: str, part_name: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Edit Instance — {layer_name}")
        self.resize(360, 220)

        layout = QVBoxLayout(self)
        hdr = QLabel(
            f"<b>{part_name}</b> (#{inst.instance_number}) — Layer "
            f"<span style=\"font-family:'Barlow'; font-weight:600; color:#38bdf8;\">{layer_name}</span>"
        )
        hdr.setWordWrap(True)
        layout.addWidget(hdr)

        form = QFormLayout()
        self.x_spin = QDoubleSpinBox()
        self.x_spin.setRange(-50000.0, 50000.0)
        self.x_spin.setDecimals(2)
        self.x_spin.setSuffix(" mm")
        self.x_spin.setValue(inst.transform.x)

        self.y_spin = QDoubleSpinBox()
        self.y_spin.setRange(-50000.0, 50000.0)
        self.y_spin.setDecimals(2)
        self.y_spin.setSuffix(" mm")
        self.y_spin.setValue(inst.transform.y)

        self.rot_spin = QDoubleSpinBox()
        self.rot_spin.setRange(-360.0, 360.0)
        self.rot_spin.setDecimals(1)
        self.rot_spin.setSingleStep(15.0)
        self.rot_spin.setSuffix("°")
        self.rot_spin.setValue(inst.transform.rotation_deg)

        quick_rot = QHBoxLayout()
        for ang in (0, 90, 180, 270):
            b = QPushButton(f"{ang}°")
            b.clicked.connect(lambda _=False, a=ang: self.rot_spin.setValue(float(a)))
            quick_rot.addWidget(b)

        self.chk_locked = QCheckBox("Lock instance (prevent drag/rotate)")
        self.chk_locked.setChecked(inst.locked)

        form.addRow("Position X:", self.x_spin)
        form.addRow("Position Y:", self.y_spin)
        form.addRow("Rotation:", self.rot_spin)
        form.addRow("Quick Angle:", quick_rot)
        form.addRow(self.chk_locked)
        layout.addLayout(form)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)


class SheetSetupDialog(QDialog):
    """Quick interactive sheet dimension & preset configuration dialog."""

    def __init__(self, width: float, height: float, margin: float, part_gap: float, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Sheet & Spacing Setup")
        self.resize(400, 240)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.preset_combo = QComboBox()
        self.preset_combo.addItem("Custom Size", None)
        for label, pw, ph in SHEET_PRESETS:
            self.preset_combo.addItem(label, (pw, ph))
        self.preset_combo.currentIndexChanged.connect(self._on_preset)

        self.w_spin = QDoubleSpinBox()
        self.w_spin.setRange(10.0, 20000.0)
        self.w_spin.setSuffix(" mm")
        self.w_spin.setValue(width)

        self.h_spin = QDoubleSpinBox()
        self.h_spin.setRange(10.0, 20000.0)
        self.h_spin.setSuffix(" mm")
        self.h_spin.setValue(height)

        self.margin_spin = QDoubleSpinBox()
        self.margin_spin.setRange(0.0, 500.0)
        self.margin_spin.setSuffix(" mm")
        self.margin_spin.setValue(margin)

        self.gap_spin = QDoubleSpinBox()
        self.gap_spin.setRange(0.0, 200.0)
        self.gap_spin.setSuffix(" mm")
        self.gap_spin.setValue(part_gap)

        form.addRow("Sheet Preset:", self.preset_combo)
        form.addRow("Sheet Width:", self.w_spin)
        form.addRow("Sheet Height:", self.h_spin)
        form.addRow("Edge Margin:", self.margin_spin)
        form.addRow("Part Gap:", self.gap_spin)
        layout.addLayout(form)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    def _on_preset(self) -> None:
        data = self.preset_combo.currentData()
        if data is not None:
            pw, ph = data
            self.w_spin.setValue(pw)
            self.h_spin.setValue(ph)


class SaveJobDialog(QDialog):
    """Interactive dialog asking where to save a .nestjob file and letting the user rename it."""

    def __init__(self, job_name: str, current_file_path: Optional[str] = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Save Nest Job (.nestjob)")
        self.resize(560, 210)
        self.selected_path: Optional[Path] = None
        self.selected_name: str = job_name or "UntitledJob"

        if current_file_path:
            cur = Path(current_file_path)
            init_dir = str(cur.parent)
            init_name = cur.stem
        else:
            init_dir = str(Path.cwd())
            init_name = job_name or "UntitledJob"

        layout = QVBoxLayout(self)
        info = QLabel(
            "Choose the folder and file name for your PlasmaNest project file "
            "(<span style=\"font-family:'Barlow'; font-weight:600; color:#38bdf8;\">.nestjob</span>)."
        )
        info.setWordWrap(True)
        layout.addWidget(info)

        form = QFormLayout()

        self.name_edit = QLineEdit(init_name)
        self.name_edit.setPlaceholderText("Enter nest job name (without .nestjob)")
        self.name_edit.textChanged.connect(self._update_preview)
        form.addRow("Job / File Name:", self.name_edit)

        dir_row = QHBoxLayout()
        self.dir_edit = QLineEdit(init_dir)
        self.dir_edit.textChanged.connect(self._update_preview)
        btn_browse = QPushButton("Browse...")
        btn_browse.clicked.connect(self._browse_folder)
        dir_row.addWidget(self.dir_edit, 1)
        dir_row.addWidget(btn_browse)
        form.addRow("Save Folder:", dir_row)

        self.preview_lbl = QLabel()
        self.preview_lbl.setStyleSheet("color: #38bdf8;")
        self.preview_lbl.setWordWrap(True)
        form.addRow("Full Path:", self.preview_lbl)

        layout.addLayout(form)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        save_btn = btns.button(QDialogButtonBox.StandardButton.Save)
        if save_btn is not None:
            save_btn.setText("Save Nest File")
            save_btn.setProperty("accent", "primary")
            save_btn.setDefault(True)
        btns.accepted.connect(self._on_save)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

        self._update_preview()
        self.name_edit.setFocus()
        self.name_edit.selectAll()

    def _compute_target(self) -> tuple[str, Path]:
        raw_name = self.name_edit.text().strip() or "UntitledJob"
        if raw_name.lower().endswith(".nestjob"):
            raw_name = raw_name[:-8].strip() or "UntitledJob"
        folder = Path(self.dir_edit.text().strip() or str(Path.cwd()))
        return raw_name, folder / f"{raw_name}.nestjob"

    def _update_preview(self) -> None:
        _, target = self._compute_target()
        self.preview_lbl.setText(str(target))

    def _browse_folder(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Select Folder to Save Nest Job", self.dir_edit.text())
        if d:
            self.dir_edit.setText(d)

    def _on_save(self) -> None:
        raw_name, target = self._compute_target()
        invalid = set('<>:"/\\|?*')
        if any(ch in invalid for ch in raw_name):
            QMessageBox.warning(
                self,
                "Invalid File Name",
                'File name cannot contain any of these characters: < > : " / \\ | ? *',
            )
            return
        if target.exists():
            ans = QMessageBox.question(
                self,
                "Overwrite Existing File",
                f"A nest job file already exists at:\n{target}\n\nOverwrite it?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        self.selected_name = raw_name
        self.selected_path = target
        self.accept()


class CuttingProcessDialog(QDialog):
    """Modal dialog asking the user whether the job is for Laser or Plasma cutting."""

    def __init__(self, current_process: str = "plasma", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Select Cutting Process — Laser or Plasma")
        self.resize(480, 250)
        self.selected_process: str = "laser" if current_process == "laser" else "plasma"

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        cur_txt = "LASER (No Lead-In / Lead-Out)" if self.selected_process == "laser" else "PLASMA (Lead-In & Lead-Out Required)"
        hdr = QLabel(
            f"<b>Choose Cutting Process</b><br>"
            f"<span style='color:#94a3b8;'>Current default for nesting &amp; cutting prep: "
            f"<b style='color:#38bdf8;'>{cur_txt}</b></span>"
        )
        hdr.setWordWrap(True)
        layout.addWidget(hdr)

        row = QHBoxLayout()
        row.setSpacing(12)

        btn_plasma = QPushButton(
            "🔥  PLASMA\n\n"
            "Lead-In & Lead-Out REQUIRED\n"
            "(Applied by default while nesting)"
        )
        btn_plasma.setMinimumHeight(110)
        btn_plasma.setProperty("accent", "primary" if self.selected_process == "plasma" else "")
        btn_plasma.clicked.connect(lambda: self._pick("plasma"))

        btn_laser = QPushButton(
            "⚡  LASER\n\n"
            "NO Lead-In / Lead-Out\n"
            "(Clean closed profiles by default)"
        )
        btn_laser.setMinimumHeight(110)
        btn_laser.setProperty("accent", "success" if self.selected_process == "laser" else "")
        btn_laser.clicked.connect(lambda: self._pick("laser"))

        row.addWidget(btn_plasma)
        row.addWidget(btn_laser)
        layout.addLayout(row)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    def _pick(self, proc: str) -> None:
        self.selected_process = proc
        self.accept()


class AllSheetsPreviewDialog(QDialog):
    """Scrollable multi-sheet grid previewing every nested sheet side-by-side with click-to-open."""

    def __init__(self, job: Job, geometry_state: GeometryState = GeometryState.CUTTING, parent=None):
        super().__init__(parent)
        self.job = job
        self.geometry_state = geometry_state
        self.selected_sheet_index: Optional[int] = None
        self._views: list = []

        n_sheets = len(job.sheets)
        self.setWindowTitle(f"All Sheets Preview ({n_sheets} sheet{'s' if n_sheets != 1 else ''}) — {job.name}")
        self.resize(1180, 760)

        layout = QVBoxLayout(self)

        # Header bar with totals & Nesting/Cutting switcher
        top = QHBoxLayout()
        total_insts = sum(len(job.instances_on_sheet(s.id)) for s in job.sheets)
        utils = []
        for s in job.sheets:
            insts = job.instances_on_sheet(s.id)
            s_area = max(1e-6, s.width * s.height)
            p_area = sum(job.parts[i.source_part_id].net_area for i in insts if i.source_part_id in job.parts)
            utils.append(min(100.0, p_area / s_area * 100.0))
        avg_util = (sum(utils) / len(utils)) if utils else 0.0

        summary = QLabel(
            f"<b>{n_sheets} Sheet{'s' if n_sheets != 1 else ''}</b>  •  "
            f"<b>{total_insts}</b> placed instance(s)  •  "
            f"Avg Utilization: <b style='color:#38bdf8;'>{avg_util:.1f}%</b>  "
            f"<span style='color:#94a3b8;'>(Scroll wheel zooms any preview • Click 'Open Sheet' to edit)</span>"
        )
        summary.setWordWrap(True)
        top.addWidget(summary, 1)

        top.addWidget(QLabel("View:"))
        self.state_combo = QComboBox()
        self.state_combo.addItem("Cutting (kerf + leads)", GeometryState.CUTTING)
        self.state_combo.addItem("Nesting (exact source)", GeometryState.NESTING)
        self.state_combo.setCurrentIndex(0 if geometry_state == GeometryState.CUTTING else 1)
        self.state_combo.currentIndexChanged.connect(self._on_state_changed)
        top.addWidget(self.state_combo)
        layout.addLayout(top)

        # Scrollable grid of sheet cards
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget()
        self._grid = QGridLayout(container)
        self._grid.setSpacing(12)
        scroll.setWidget(container)
        layout.addWidget(scroll, 1)

        self._populate_cards()

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        btns.rejected.connect(self.reject)
        btns.accepted.connect(self.accept)
        layout.addWidget(btns)

    def _populate_cards(self) -> None:
        from app.ui.workspace import VectorWorkspace

        while self._grid.count():
            item = self._grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._views.clear()

        sheets = self.job.sheets
        cols = 1 if len(sheets) == 1 else 2

        for idx, sheet in enumerate(sheets):
            insts = self.job.instances_on_sheet(sheet.id)
            s_area = max(1e-6, sheet.width * sheet.height)
            p_area = sum(self.job.parts[i.source_part_id].net_area for i in insts if i.source_part_id in self.job.parts)
            util = min(100.0, p_area / s_area * 100.0)
            lead_count = sum(len(i.leads) for i in insts)

            card = QGroupBox(f"Sheet {sheet.index} of {len(sheets)}  —  {sheet.width:.0f} × {sheet.height:.0f} mm")
            cv = QVBoxLayout(card)
            cv.setSpacing(6)

            hdr = QHBoxLayout()
            util_color = "#34d399" if util >= 65.0 else ("#fbbf24" if util >= 35.0 else "#94a3b8")
            meta = QLabel(
                f"Instances: <b>{len(insts)}</b>  •  "
                f"Utilization: <b style='color:{util_color};'>{util:.1f}%</b>  •  "
                f"Leads: <b>{lead_count}</b>"
            )
            hdr.addWidget(meta, 1)
            btn_open = QPushButton(f"Open Sheet {sheet.index}")
            btn_open.setProperty("accent", "primary")
            btn_open.clicked.connect(lambda _=False, i=idx: self._open_sheet(i))
            hdr.addWidget(btn_open)
            cv.addLayout(hdr)

            view = VectorWorkspace()
            view.setMinimumHeight(290)
            view.set_geometry_state(self.geometry_state)
            view.set_grid_enabled(True)
            view.render_job_sheet(self.job, sheet)
            cv.addWidget(view, 1)
            self._views.append(view)

            self._grid.addWidget(card, idx // cols, idx % cols)

        QTimer.singleShot(0, self._fit_all_views)

    def _fit_all_views(self) -> None:
        for v in self._views:
            v.fit_sheet()

    def _on_state_changed(self) -> None:
        raw = self.state_combo.currentData()
        if isinstance(raw, GeometryState):
            self.geometry_state = raw
            self._populate_cards()

    def _open_sheet(self, sheet_idx: int) -> None:
        self.selected_sheet_index = sheet_idx
        self.accept()
