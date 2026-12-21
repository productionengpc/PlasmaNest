"""Full MainWindow wiring all Stage 1-7 features with modern interactive CAD UX, dialogs, and full keyboard shortcuts."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QEvent, QItemSelectionModel, QPoint, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QColor, QDesktopServices, QDragEnterEvent, QDropEvent, QKeyEvent, QKeySequence
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QStatusBar,
    QTabBar,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from app.jobs import RecoveryManager, load_job, save_job_atomic
from app.ui.dialogs import (
    AllSheetsPreviewDialog,
    CuttingProcessDialog,
    InstanceTransformDialog,
    SHEET_PRESETS,
    SaveJobDialog,
    SheetSetupDialog,
    ShortcutsDialog,
)
from app.ui.export_dialog import ExportDxfDialog
from app.ui.import_dialog import ImportPreviewDialog, PartFaceSelectDialog
from app.ui.layer_panel import LayerPanel
from app.ui.theme import load_barlow_fonts
from app.ui.workspace import VectorWorkspace
from core.commands import (
    CommandStack,
    JobSnapshotCommand,
    LockInstanceCommand,
    TransformInstanceCommand,
)
from core.dxf_io.importer import filter_part_contours, repair_part
from core.geometry import Transform2D, rotate_transform_about_point
from core.layers import delete_instance, isolate_instance, set_instance_color, show_all_instances
from core.models import GeometryState, Job, LeadStyle, Sheet
from core.nesting import NestingWorker, validate_sheet_placements
from core.parts import (
    add_part_to_job,
    apply_instance_transform,
    duplicate_part,
    remove_part,
    rename_part,
    update_part_quantity,
)
from core.plasma import prepare_instance_plasma, prepare_job_plasma
from core.profiles import load_machine_profile, save_machine_profile
from core.reports import build_job_report, export_report_csv, export_report_pdf
from core.simulation import SimulationPlayer, build_sheet_simulation


class MainWindow(QMainWindow):
    def __init__(self, job: Optional[Job] = None, recovery_dir: Optional[Path] = None):
        super().__init__()
        load_barlow_fonts()
        self.job = job or Job(name="UntitledJob")
        self.current_sheet_index = 0
        self._all_sheets_overview = False
        self.cmd_stack = CommandStack()
        self._dirty = False
        self._worker: Optional[NestingWorker] = None
        self._worker_timer: Optional[QTimer] = None
        self._progress_dlg: Optional[QProgressDialog] = None
        self._pre_nest_snapshot: Optional[dict] = None
        self._sim_player: Optional[SimulationPlayer] = None
        self._sim_timer = QTimer(self)
        self._sim_timer.timeout.connect(self._on_sim_tick)
        self._selected_iid: Optional[str] = None
        self._syncing_selection = False
        self._last_save_dir: Optional[str] = None

        # Load default sample machine profile if available
        default_prof = Path("profiles/example_plasma.json")
        if default_prof.is_file():
            try:
                self.job.machine_profile = load_machine_profile(default_prof)
            except Exception:
                pass

        self.recovery = RecoveryManager(recovery_dir or (Path.home() / ".plasmanest_recovery"))
        self.autosave_timer = QTimer(self)
        self.autosave_timer.timeout.connect(self._on_autosave)
        self.autosave_timer.start(60_000)

        self.setAcceptDrops(True)
        self.resize(1480, 900)

        self._build_layout()
        self._build_actions_menus_and_toolbar()
        self._build_statusbar()
        self._sync_controls_from_job()
        self._refresh_all()
        self._update_window_title()

        # Check crash recovery
        if self.recovery.needs_recovery():
            ans = QMessageBox.question(
                self,
                "Recover Previous Session",
                "An autosave from an unexpected exit was found. Recover it now?",
            )
            if ans == QMessageBox.StandardButton.Yes:
                rec = self.recovery.recover_job()
                if rec is not None:
                    self.job = rec
                    self._mark_dirty(True)
                    self._sync_controls_from_job()
                    self._refresh_all()
        self.recovery.start_session()

    # --- Dirty state & window title ---

    def _mark_dirty(self, dirty: bool = True) -> None:
        self._dirty = dirty
        self._update_window_title()

    def _update_window_title(self) -> None:
        star = "*" if self._dirty else ""
        path_note = f" [{Path(self.job.file_path).name}]" if self.job.file_path else ""
        self.setWindowTitle(
            f"PlasmaNest — {self.job.name}{star}{path_note}  (DXF Nesting & Plasma Prep)"
        )

    def _confirm_discard_or_save(self, action_label: str) -> bool:
        """If there are unsaved changes, ask Save / Discard / Cancel. Returns True to proceed."""
        if not self._dirty:
            return True
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Unsaved Changes")
        box.setText(f"Save changes to '{self.job.name}' before {action_label}?")
        box.setStandardButtons(
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel
        )
        box.setDefaultButton(QMessageBox.StandardButton.Save)
        res = box.exec()
        if res == QMessageBox.StandardButton.Cancel:
            return False
        if res == QMessageBox.StandardButton.Save:
            return self._on_save_job()
        return True

    def closeEvent(self, event) -> None:
        if not self._confirm_discard_or_save("closing PlasmaNest"):
            event.ignore()
            return
        self.recovery.end_session_cleanly()
        super().closeEvent(event)

    # --- Drag & Drop (.dxf / .nestjob) ---

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                suf = Path(url.toLocalFile()).suffix.lower()
                if suf in (".dxf", ".nestjob"):
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        dxf_files = []
        job_file = None
        for url in event.mimeData().urls():
            fp = url.toLocalFile()
            suf = Path(fp).suffix.lower()
            if suf == ".dxf":
                dxf_files.append(fp)
            elif suf == ".nestjob":
                job_file = fp
        if job_file:
            self._open_job_path(job_file)
        if dxf_files:
            self._import_dxf_files(dxf_files)
        event.acceptProposedAction()

    # --- Single-key CAD shortcuts (only when not editing text/numbers) ---

    def _is_editing_text(self) -> bool:
        w = self.focusWidget()
        return isinstance(w, (QLineEdit, QAbstractSpinBox, QTextEdit, QPlainTextEdit))

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape and self.workspace.is_rotating:
            self.workspace.cancel_rotate_mode()
            event.accept()
            return
        if not self._is_editing_text():
            key = event.key()
            mods = event.modifiers()
            no_ctrl = not (mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier))
            shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)

            if no_ctrl:
                if key == Qt.Key.Key_R:
                    self._rotate_selected_by(-90.0 if shift else 90.0)
                    event.accept()
                    return
                if key == Qt.Key.Key_F and not shift:
                    self.workspace.fit_sheet()
                    event.accept()
                    return
                if key == Qt.Key.Key_G and not shift:
                    self.act_grid.toggle()
                    event.accept()
                    return
                if key == Qt.Key.Key_S and not shift:
                    self.act_snap.toggle()
                    event.accept()
                    return
                if key == Qt.Key.Key_M and not shift:
                    self.act_measure.toggle()
                    event.accept()
                    return
                if key == Qt.Key.Key_K and not shift:
                    self.act_kerf.toggle()
                    event.accept()
                    return
                if key == Qt.Key.Key_L and not shift:
                    self._on_toggle_lock_selected()
                    event.accept()
                    return
                if key == Qt.Key.Key_Space and not shift:
                    if self._sim_timer.isActive():
                        self._on_sim_pause()
                    else:
                        self._on_sim_play()
                    event.accept()
                    return
                if key == Qt.Key.Key_Tab and not shift:
                    nxt = 1 if self.state_combo.currentIndex() == 0 else 0
                    self.state_combo.setCurrentIndex(nxt)
                    event.accept()
                    return
                if key == Qt.Key.Key_Escape:
                    if self.act_measure.isChecked():
                        self.act_measure.setChecked(False)
                    self.workspace.clear_selection()
                    event.accept()
                    return
                if key == Qt.Key.Key_Delete:
                    if self.workspace.selected_instance_ids():
                        self._on_delete_selected_instances()
                        event.accept()
                        return
                if key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
                    if self.workspace.selected_instance_ids():
                        step = 10.0 if shift else 1.0
                        dx = -step if key == Qt.Key.Key_Left else (step if key == Qt.Key.Key_Right else 0.0)
                        dy = step if key == Qt.Key.Key_Up else (-step if key == Qt.Key.Key_Down else 0.0)
                        self._nudge_selected(dx, dy)
                        event.accept()
                        return
                if key == Qt.Key.Key_PageUp:
                    self._switch_sheet_delta(-1)
                    event.accept()
                    return
                if key == Qt.Key.Key_PageDown:
                    self._switch_sheet_delta(1)
                    event.accept()
                    return
        super().keyPressEvent(event)

    # --- Actions, Menus & Toolbar ---

    def _make_action(
        self,
        label: str,
        slot,
        shortcut: Optional[str | QKeySequence | QKeySequence.StandardKey] = None,
        tooltip: str = "",
        checkable: bool = False,
        checked: bool = False,
    ) -> QAction:
        act = QAction(label, self)
        if shortcut is not None:
            act.setShortcut(shortcut)
            act.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
        if tooltip:
            act.setToolTip(tooltip)
            act.setStatusTip(tooltip)
        if checkable:
            act.setCheckable(True)
            act.setChecked(checked)
            act.toggled.connect(slot)
        else:
            act.triggered.connect(slot)
        return act

    def _build_actions_menus_and_toolbar(self) -> None:
        # File actions
        self.act_new = self._make_action("New Job", self._on_new_job, QKeySequence.StandardKey.New, "Create a new empty job (Ctrl+N)")
        self.act_open = self._make_action("Open Job...", self._on_open_job, QKeySequence.StandardKey.Open, "Open an existing .nestjob file (Ctrl+O)")
        self.act_save = self._make_action("Save", self._on_save_job, QKeySequence.StandardKey.Save, "Save current job (Ctrl+S)")
        self.act_save_as = self._make_action("Save As...", self._on_save_job_as, "Ctrl+Shift+S", "Save job to a new file (Ctrl+Shift+S)")
        self.act_import = self._make_action("Import DXF...", self._on_import_dxf, "Ctrl+I", "Import one or more DXF part files (Ctrl+I)")
        self.act_rename_job = self._make_action("Rename Job...", self._on_rename_job, "F2", "Rename the current job (F2)")
        self.act_export_dxf = self._make_action("Export DXF...", self._on_export_dxf, "Ctrl+E", "Export sheet DXFs & Job Card (Ctrl+E)")
        self.act_export_reports = self._make_action("Reports...", self._on_export_reports, "Ctrl+Shift+E", "Export CSV / PDF Job Card reports (Ctrl+Shift+E)")
        self.act_quit = self._make_action("Exit", self.close, "Ctrl+Q", "Exit PlasmaNest (Ctrl+Q)")

        # Edit actions
        self.act_undo = self._make_action("Undo", self._on_undo, QKeySequence.StandardKey.Undo, "Undo last action (Ctrl+Z)")
        self.act_redo = self._make_action("Redo", self._on_redo, [QKeySequence.StandardKey.Redo, QKeySequence("Ctrl+Y"), QKeySequence("Ctrl+Shift+Z")][1], "Redo last undone action (Ctrl+Y)")
        self.act_redo.setShortcuts([QKeySequence("Ctrl+Y"), QKeySequence("Ctrl+Shift+Z")])
        self.act_select_all = self._make_action("Select All", self.workspace.select_all_instances, QKeySequence.StandardKey.SelectAll, "Select all instances on current sheet (Ctrl+A)")
        self.act_rotate_cw = self._make_action("Rotate +90°", self._on_rotate_selected, None, "Rotate selected instance(s) +90° (R)")
        self.act_rotate_ccw = self._make_action("Rotate -90°", lambda: self._rotate_selected_by(-90.0), None, "Rotate selected instance(s) -90° (Shift+R)")
        self.act_interactive_rotate = self._make_action(
            "Rotate",
            self._on_interactive_rotate_toggled,
            "Ctrl+R",
            "AutoCAD-style Rotate: select part → pick center of rotation → rotate visually or enter degrees (Ctrl+R)",
            checkable=True,
            checked=False,
        )
        self.act_rotate_custom = self._make_action("Rotate by Angle Dialog...", self._on_rotate_custom, None, "Rotate selected instance(s) by an angle via dialog")
        self.act_toggle_lock = self._make_action("Lock / Unlock Selected", self._on_toggle_lock_selected, None, "Toggle lock on selected instance(s) (L)")
        self.act_dup_part = self._make_action("Duplicate Selected Part", self._on_duplicate_part, "Ctrl+D", "Duplicate selected part in Parts table (Ctrl+D)")
        self.act_del_inst = self._make_action("Delete Selected Instance(s)", self._on_delete_selected_instances, None, "Delete selected instance(s) (Delete)")

        # Nest & Plasma actions
        self.act_cutting_process = self._make_action(
            "Mode: Plasma",
            self._on_choose_cutting_process,
            "Ctrl+Shift+L",
            "Choose Laser (no leads) or Plasma (lead-in & lead-out required) — default while nesting (Ctrl+Shift+L)",
        )
        self.act_sheet_setup = self._make_action("Sheet & Spacing Setup...", self._on_sheet_setup_dialog, "Ctrl+Shift+P", "Configure sheet presets, dimensions, margin, and gap (Ctrl+Shift+P)")
        self.act_nest = self._make_action("Auto Nest", self._on_nest, "F5", "Auto-nest all parts onto sheet(s) (F5)")
        self.act_plasma = self._make_action("Plasma Prep", lambda _=False: self._on_plasma_prep(show_dialog=True), "F6", "Generate kerf compensation & lead-in/out geometry (F6)")
        self.act_validate = self._make_action("Validate", self._on_validate, "F7", "Check for overlaps or out-of-bounds parts (F7)")
        self.act_kerf = self._make_action("Kerf: ON", self._on_kerf_toggled, None, "Toggle kerf compensation ON/OFF (K)", checkable=True, checked=True)
        self.act_microjoints = self._make_action("Microjoints: OFF", self._on_microjoints_toggled, None, "Toggle microjoints (tabs) ON/OFF and regenerate immediately", checkable=True, checked=False)

        # View actions
        self.act_preview_all_sheets = self._make_action(
            "Preview All Sheets...",
            self._on_preview_all_sheets,
            "Ctrl+Shift+V",
            "Preview all nested sheets side-by-side (Ctrl+Shift+V)",
        )
        self.act_fit = self._make_action("Fit", lambda: self.workspace.fit_sheet(), "Ctrl+0", "Fit sheet to viewport (F or Ctrl+0)")
        self.act_zoom_in = self._make_action("Zoom In", self.workspace.zoom_in, QKeySequence.StandardKey.ZoomIn, "Zoom in (Ctrl++)")
        self.act_zoom_out = self._make_action("Zoom Out", self.workspace.zoom_out, QKeySequence.StandardKey.ZoomOut, "Zoom out (Ctrl+-)")
        self.act_grid = self._make_action("Grid", self.workspace.set_grid_enabled, None, "Toggle background grid (G)", checkable=True, checked=True)
        self.act_snap = self._make_action("Snap", self.workspace.set_snap_enabled, None, "Toggle snap-to-grid when dragging (S)", checkable=True, checked=False)
        self.act_measure = self._make_action("Measure", self.workspace.set_measure_mode, None, "Measure distance between two points (M)", checkable=True, checked=False)

        # Help actions
        self.act_shortcuts = self._make_action("Keyboard Shortcuts & Guide...", self._on_show_shortcuts, "F1", "View all keyboard shortcuts and tips (F1)")
        self.act_about = self._make_action("About PlasmaNest...", self._on_about, None, "About PlasmaNest")

        # --- Menu Bar ---
        mb = self.menuBar()

        m_file = mb.addMenu("&File")
        for a in (
            self.act_new,
            self.act_open,
            None,
            self.act_save,
            self.act_save_as,
            self.act_rename_job,
            None,
            self.act_import,
            None,
            self.act_export_dxf,
            self.act_export_reports,
            None,
            self.act_quit,
        ):
            m_file.addSeparator() if a is None else m_file.addAction(a)

        m_edit = mb.addMenu("&Edit")
        for a in (
            self.act_undo,
            self.act_redo,
            None,
            self.act_select_all,
            None,
            self.act_interactive_rotate,
            self.act_rotate_cw,
            self.act_rotate_ccw,
            self.act_rotate_custom,
            self.act_toggle_lock,
            None,
            self.act_dup_part,
            self.act_del_inst,
        ):
            m_edit.addSeparator() if a is None else m_edit.addAction(a)

        m_nest = mb.addMenu("&Nest && Plasma")
        for a in (
            self.act_cutting_process,
            self.act_sheet_setup,
            None,
            self.act_nest,
            self.act_plasma,
            self.act_validate,
            None,
            self.act_kerf,
            self.act_microjoints,
        ):
            m_nest.addSeparator() if a is None else m_nest.addAction(a)

        m_view = mb.addMenu("&View")
        for a in (
            self.act_preview_all_sheets,
            None,
            self.act_fit,
            self.act_zoom_in,
            self.act_zoom_out,
            None,
            self.act_grid,
            self.act_snap,
            self.act_measure,
        ):
            m_view.addSeparator() if a is None else m_view.addAction(a)

        m_help = mb.addMenu("&Help")
        m_help.addAction(self.act_shortcuts)
        m_help.addSeparator()
        m_help.addAction(self.act_about)

        # --- Toolbar ---
        tb = QToolBar("Main")
        tb.setMovable(False)
        self.addToolBar(tb)

        for a in (self.act_new, self.act_open, self.act_save, self.act_save_as, self.act_import):
            tb.addAction(a)

        tb.addSeparator()
        for a in (self.act_undo, self.act_redo, self.act_interactive_rotate, self.act_rotate_cw):
            tb.addAction(a)

        tb.addSeparator()
        for a in (self.act_cutting_process, self.act_nest, self.act_plasma, self.act_validate, self.act_export_dxf, self.act_export_reports, self.act_kerf, self.act_microjoints):
            tb.addAction(a)

        # Highlight primary workflow toolbar actions
        self._tb = tb
        for act, accent in (
            (self.act_import, "primary"),
            (self.act_cutting_process, "amber"),
            (self.act_nest, "success"),
            (self.act_plasma, "amber"),
            (self.act_export_dxf, "purple"),
        ):
            btn = tb.widgetForAction(act)
            if btn is not None:
                btn.setProperty("accent", accent)

        tb.addSeparator()
        for a in (self.act_fit, self.act_grid, self.act_snap, self.act_measure):
            tb.addAction(a)

        tb.addSeparator()
        tb.addWidget(QLabel(" State: "))
        self.state_combo = QComboBox()
        self.state_combo.setToolTip("Switch between Nesting (exact source) and Cutting (kerf + leads) view (Tab)")
        self.state_combo.addItem("Nesting", GeometryState.NESTING)
        self.state_combo.addItem("Cutting", GeometryState.CUTTING)
        self.state_combo.currentIndexChanged.connect(self._on_state_changed)
        tb.addWidget(self.state_combo)

        tb.addWidget(QLabel(" Sheet: "))
        self.sheet_combo = QComboBox()
        self.sheet_combo.setToolTip("Switch active sheet (PgUp / PgDn)")
        self.sheet_combo.currentIndexChanged.connect(self._on_sheet_changed)
        tb.addWidget(self.sheet_combo)

        tb.addSeparator()
        tb.addAction(self.act_shortcuts)

    def _build_layout(self) -> None:
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Center: Vector workspace
        self.workspace = VectorWorkspace()
        self.workspace.cursorMoved.connect(self._on_cursor_moved)
        self.workspace.measureUpdated.connect(lambda msg: self.statusBar().showMessage(msg, 6000))
        self.workspace.instanceMoved.connect(self._on_instance_dragged)
        self.workspace.instanceSelected.connect(self._on_instance_selected)
        self.workspace.instancesSelected.connect(self._on_instances_selected)
        self.workspace.selectionCleared.connect(self._on_selection_cleared)
        self.workspace.instanceDoubleClicked.connect(self._on_edit_instance_dialog)
        self.workspace.contextMenuRequested.connect(self._on_workspace_context_menu)
        self.workspace.sheetOverviewActivated.connect(self._select_sheet_index)
        self.workspace.rotateStatusChanged.connect(self._on_rotate_status_changed)
        self.workspace.rotateAnglePreviewChanged.connect(self._on_rotate_angle_preview_changed)
        self.workspace.rotateCommitted.connect(self._on_interactive_rotate_committed)
        self.workspace.rotateCancelled.connect(self._on_interactive_rotate_cancelled)

        # Left panel: Parts & Layers
        self.left_tabs = QTabWidget()
        parts_widget = QWidget()
        parts_layout = QVBoxLayout(parts_widget)

        parts_top = QHBoxLayout()
        self.parts_search_edit = QLineEdit()
        self.parts_search_edit.setPlaceholderText("Search parts...")
        self.parts_search_edit.setClearButtonEnabled(True)
        self.parts_search_edit.textChanged.connect(self._refresh_parts_table)
        self.parts_count_lbl = QLabel("0 parts")
        self.parts_count_lbl.setStyleSheet("color: #94a3b8; font-weight: 600;")
        parts_top.addWidget(self.parts_search_edit, 1)
        parts_top.addWidget(self.parts_count_lbl)
        parts_layout.addLayout(parts_top)

        self.parts_table = QTableWidget(0, 11)
        self.parts_table.setHorizontalHeaderLabels(
            ["#", "Name", "Qty", "W (mm)", "H (mm)", "Area", "Perim", "Mat", "Thick", "Rots", "Status"]
        )
        self.parts_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.parts_table.setAlternatingRowColors(True)
        self.parts_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.parts_table.verticalHeader().setVisible(False)
        self.parts_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.parts_table.customContextMenuRequested.connect(self._on_parts_context_menu)
        self.parts_table.itemChanged.connect(self._on_part_table_edited)
        self.parts_table.itemSelectionChanged.connect(self._on_parts_table_selection_changed)
        self.parts_table.cellDoubleClicked.connect(self._on_parts_table_double_clicked)
        parts_layout.addWidget(self.parts_table)

        btn_row = QHBoxLayout()
        btn_add = QPushButton("Add DXF")
        btn_add.setProperty("accent", "primary")
        btn_add.setToolTip("Import DXF part(s) (Ctrl+I) — or drag & drop files onto window")
        btn_add.clicked.connect(self._on_import_dxf)

        btn_qty_dec = QPushButton("-1")
        btn_qty_dec.setToolTip("Decrease selected part quantity by 1")
        btn_qty_dec.setMaximumWidth(36)
        btn_qty_dec.clicked.connect(lambda: self._adjust_selected_part_qty(-1))

        btn_qty_inc = QPushButton("+1")
        btn_qty_inc.setToolTip("Increase selected part quantity by 1")
        btn_qty_inc.setMaximumWidth(36)
        btn_qty_inc.clicked.connect(lambda: self._adjust_selected_part_qty(1))

        btn_rep = QPushButton("Repair")
        btn_rep.setToolTip("Auto-repair duplicates, zero-length entities, and small gaps")
        btn_rep.clicked.connect(self._on_repair_part)

        btn_dup = QPushButton("Dup")
        btn_dup.setToolTip("Duplicate selected part (Ctrl+D)")
        btn_dup.clicked.connect(self._on_duplicate_part)

        btn_rem = QPushButton("Remove")
        btn_rem.setProperty("accent", "danger")
        btn_rem.setToolTip("Remove selected part from job")
        btn_rem.clicked.connect(self._on_remove_part)

        for b in (btn_add, btn_qty_dec, btn_qty_inc, btn_rep, btn_dup, btn_rem):
            btn_row.addWidget(b)
        parts_layout.addLayout(btn_row)
        self.left_tabs.addTab(parts_widget, "Parts")

        self.layer_panel = LayerPanel()
        self.layer_panel.layersChanged.connect(self._on_layers_changed)
        self.layer_panel.selectInstanceRequested.connect(self.workspace.select_instance)
        self.layer_panel.zoomInstanceRequested.connect(self.workspace.zoom_to_instance)
        self.left_tabs.addTab(self.layer_panel, "Layers")
        splitter.addWidget(self.left_tabs)

        # Center: Sheet switcher bar + Vector workspace + simulation bar
        center_w = QWidget()
        center_l = QVBoxLayout(center_w)
        center_l.setContentsMargins(0, 0, 0, 0)
        center_l.setSpacing(4)

        sheet_bar = QHBoxLayout()
        sheet_bar.setContentsMargins(6, 4, 6, 0)
        sheet_bar.setSpacing(4)
        self.btn_prev_sheet = QPushButton("◀")
        self.btn_prev_sheet.setMaximumWidth(32)
        self.btn_prev_sheet.setToolTip("Previous Sheet (PgUp)")
        self.btn_prev_sheet.clicked.connect(lambda: self._switch_sheet_delta(-1))

        self.sheet_tabs = QTabBar()
        self.sheet_tabs.setExpanding(False)
        self.sheet_tabs.setDrawBase(False)
        self.sheet_tabs.currentChanged.connect(self._on_sheet_tab_changed)

        self.btn_next_sheet = QPushButton("▶")
        self.btn_next_sheet.setMaximumWidth(32)
        self.btn_next_sheet.setToolTip("Next Sheet (PgDn)")
        self.btn_next_sheet.clicked.connect(lambda: self._switch_sheet_delta(1))

        self.btn_preview_all = QPushButton("⊞ Preview All Sheets")
        self.btn_preview_all.setProperty("accent", "primary")
        self.btn_preview_all.setToolTip("Open side-by-side preview of all sheets (Ctrl+Shift+V)")
        self.btn_preview_all.clicked.connect(self._on_preview_all_sheets)

        sheet_bar.addWidget(self.btn_prev_sheet)
        sheet_bar.addWidget(self.sheet_tabs, 1)
        sheet_bar.addWidget(self.btn_next_sheet)
        sheet_bar.addWidget(self.btn_preview_all)
        center_l.addLayout(sheet_bar)

        # Collapsible AutoCAD-style Interactive Rotate Command Bar
        self.rotate_bar = QFrame()
        self.rotate_bar.setObjectName("rotateCommandBar")
        self.rotate_bar.setStyleSheet(
            "QFrame#rotateCommandBar {"
            "  background-color: #0f2537;"
            "  border: 1px solid #38bdf8;"
            "  border-radius: 6px;"
            "  margin: 0px 6px;"
            "}"
        )
        rot_bar_l = QHBoxLayout(self.rotate_bar)
        rot_bar_l.setContentsMargins(10, 5, 10, 5)
        rot_bar_l.setSpacing(8)
        self.rotate_prompt_lbl = QLabel("ROTATE: Click a part to rotate")
        self.rotate_prompt_lbl.setStyleSheet("color: #e0f2fe; font-weight: 600;")
        rot_bar_l.addWidget(self.rotate_prompt_lbl, 1)

        self.btn_rotate_use_center = QPushButton("Use Part Center")
        self.btn_rotate_use_center.setToolTip("Set the center of rotation to the selected part's geometric center")
        self.btn_rotate_use_center.clicked.connect(self._on_rotate_use_part_center)
        rot_bar_l.addWidget(self.btn_rotate_use_center)

        self.rotate_angle_lbl = QLabel("Angle:")
        self.rotate_angle_lbl.setStyleSheet("color: #bae6fd; font-weight: 600;")
        rot_bar_l.addWidget(self.rotate_angle_lbl)

        self.rotate_angle_spin = QDoubleSpinBox()
        self.rotate_angle_spin.setRange(-360.0, 360.0)
        self.rotate_angle_spin.setDecimals(1)
        self.rotate_angle_spin.setSingleStep(15.0)
        self.rotate_angle_spin.setSuffix("°")
        self.rotate_angle_spin.setMinimumWidth(92)
        self.rotate_angle_spin.setToolTip("Type exact rotation angle in degrees (CCW positive) and press Enter")
        self.rotate_angle_spin.valueChanged.connect(self._on_rotate_angle_spin_changed)
        self.rotate_angle_spin.installEventFilter(self)
        rot_bar_l.addWidget(self.rotate_angle_spin)

        self.btn_rotate_apply = QPushButton("Apply")
        self.btn_rotate_apply.setProperty("accent", "success")
        self.btn_rotate_apply.setToolTip("Apply rotation angle (Enter)")
        self.btn_rotate_apply.clicked.connect(self._on_rotate_bar_apply)
        rot_bar_l.addWidget(self.btn_rotate_apply)

        self.btn_rotate_cancel = QPushButton("Cancel (Esc)")
        self.btn_rotate_cancel.clicked.connect(self.workspace.cancel_rotate_mode)
        rot_bar_l.addWidget(self.btn_rotate_cancel)

        self.rotate_bar.setVisible(False)
        center_l.addWidget(self.rotate_bar)

        center_l.addWidget(self.workspace, 1)

        sim_bar = QHBoxLayout()
        sim_bar.setContentsMargins(6, 2, 6, 4)
        sim_bar.addWidget(QLabel("Simulate:"))
        for label, tip, slot in [
            ("▶ Play", "Play cut simulation (Space)", self._on_sim_play),
            ("⏸ Pause", "Pause simulation (Space)", self._on_sim_pause),
            ("⏹ Stop", "Stop & clear simulation overlay", self._on_sim_stop),
            ("◀ Step", "Step backward one segment", self._on_sim_step_back),
            ("Step ▶", "Step forward one segment", self._on_sim_step_fwd),
        ]:
            b = QPushButton(label)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            sim_bar.addWidget(b)
        self.sim_speed = QDoubleSpinBox()
        self.sim_speed.setRange(0.25, 10.0)
        self.sim_speed.setValue(1.0)
        self.sim_speed.setPrefix("Speed ")
        self.sim_speed.setSuffix("x")
        sim_bar.addWidget(self.sim_speed)
        self.sim_status_lbl = QLabel("Idle  •  Tip: Drag & drop DXFs or press F1 for shortcuts")
        sim_bar.addWidget(self.sim_status_lbl, 1)
        center_l.addLayout(sim_bar)
        splitter.addWidget(center_w)

        # Right panel: Sheet/Nesting, Plasma/Profile, Properties
        self.right_tabs = QTabWidget()

        # Tab 1: Sheet & Nesting (clean scrollable card layout)
        sheet_scroll = QScrollArea()
        sheet_scroll.setWidgetResizable(True)
        sheet_w = QWidget()
        sheet_v = QVBoxLayout(sheet_w)
        sheet_v.setSpacing(8)

        grp_sheet = QGroupBox("Sheet Dimensions & Spacing")
        sform = QFormLayout(grp_sheet)
        self.sheet_preset_combo = QComboBox()
        self.sheet_preset_combo.addItem("Custom / Manual", None)
        for label, pw, ph in SHEET_PRESETS:
            self.sheet_preset_combo.addItem(label, (pw, ph))
        self.sheet_preset_combo.currentIndexChanged.connect(self._on_sheet_preset_selected)

        self.sheet_w = QDoubleSpinBox(); self.sheet_w.setRange(10, 20000); self.sheet_w.setValue(2500); self.sheet_w.setSuffix(" mm")
        self.sheet_h = QDoubleSpinBox(); self.sheet_h.setRange(10, 20000); self.sheet_h.setValue(1250); self.sheet_h.setSuffix(" mm")
        self.sheet_margin = QDoubleSpinBox(); self.sheet_margin.setRange(0, 500); self.sheet_margin.setValue(10); self.sheet_margin.setSuffix(" mm")
        self.part_gap = QDoubleSpinBox(); self.part_gap.setRange(0, 200); self.part_gap.setValue(5); self.part_gap.setSuffix(" mm")
        for lbl, w in [
            ("Preset:", self.sheet_preset_combo),
            ("Sheet Width:", self.sheet_w),
            ("Sheet Height:", self.sheet_h),
            ("Edge Margin:", self.sheet_margin),
            ("Part Gap:", self.part_gap),
        ]:
            sform.addRow(lbl, w)
        sheet_v.addWidget(grp_sheet)

        grp_nest = QGroupBox("Nesting Options")
        nform = QFormLayout(grp_nest)
        self.seed_spin = QSpinBox(); self.seed_spin.setRange(0, 999999); self.seed_spin.setValue(42)
        self.time_limit = QDoubleSpinBox(); self.time_limit.setRange(0.5, 300.0); self.time_limit.setValue(15.0); self.time_limit.setSuffix(" s")
        self.chk_hole_nest = QCheckBox("Enable Hole Nesting")
        self.chk_common_line = QCheckBox("Enable Common-Line Cutting")
        self.chk_heat_spread = QCheckBox("Enable Heat Spread Sequence")
        self.chk_marking = QCheckBox("Enable Part Marking Layer")
        nform.addRow("Seed:", self.seed_spin)
        nform.addRow("Time Limit:", self.time_limit)
        for chk in (self.chk_hole_nest, self.chk_common_line, self.chk_heat_spread, self.chk_marking):
            nform.addRow(chk)
        sheet_v.addWidget(grp_nest)

        grp_mj = QGroupBox("Microjoints (Tabs)")
        mj_form = QFormLayout(grp_mj)
        self.chk_microjoints = QCheckBox("Enable Microjoints")
        self.chk_microjoints.setToolTip("Check or uncheck to immediately add or remove microjoint tabs on all parts")
        self.chk_microjoints.toggled.connect(self._on_microjoints_toggled)
        self.mj_count_spin = QSpinBox()
        self.mj_count_spin.setRange(1, 8)
        self.mj_count_spin.setValue(2)
        self.mj_count_spin.setEnabled(False)
        self.mj_len_spin = QDoubleSpinBox()
        self.mj_len_spin.setRange(0.5, 20.0)
        self.mj_len_spin.setSingleStep(0.5)
        self.mj_len_spin.setValue(2.0)
        self.mj_len_spin.setSuffix(" mm")
        self.mj_len_spin.setEnabled(False)
        self.mj_count_spin.valueChanged.connect(self._on_microjoint_params_changed)
        self.mj_len_spin.valueChanged.connect(self._on_microjoint_params_changed)
        mj_form.addRow(self.chk_microjoints)
        mj_form.addRow("Tabs per Part:", self.mj_count_spin)
        mj_form.addRow("Tab Width:", self.mj_len_spin)
        sheet_v.addWidget(grp_mj)

        btn_apply_sheet = QPushButton("Apply Sheet Settings")
        btn_apply_sheet.clicked.connect(self._on_apply_settings)
        btn_quick_nest = QPushButton("Auto Nest Now (F5)")
        btn_quick_nest.setProperty("accent", "success")
        btn_quick_nest.clicked.connect(self._on_nest)
        sheet_v.addWidget(btn_apply_sheet)
        sheet_v.addWidget(btn_quick_nest)
        sheet_v.addStretch(1)
        sheet_scroll.setWidget(sheet_w)
        self.right_tabs.addTab(sheet_scroll, "Sheet/Nest")

        # Tab 2: Plasma / Laser & Machine Profile (clean scrollable card layout)
        plasma_scroll = QScrollArea()
        plasma_scroll.setWidgetResizable(True)
        plasma_w = QWidget()
        plasma_v = QVBoxLayout(plasma_w)
        plasma_v.setSpacing(8)

        grp_proc = QGroupBox("Cutting Process (Default While Nesting)")
        proc_v = QVBoxLayout(grp_proc)
        self.process_status_lbl = QLabel("PLASMA — Lead-In & Lead-Out required")
        self.process_status_lbl.setWordWrap(True)
        self.process_status_lbl.setStyleSheet("color: #fbbf24; font-weight: 600;")
        btn_choose_proc = QPushButton("Choose Laser / Plasma... (Ctrl+Shift+L)")
        btn_choose_proc.setProperty("accent", "primary")
        btn_choose_proc.clicked.connect(self._on_choose_cutting_process)
        proc_v.addWidget(self.process_status_lbl)
        proc_v.addWidget(btn_choose_proc)
        plasma_v.addWidget(grp_proc)

        grp_prof = QGroupBox("Machine Profile")
        prof_v = QVBoxLayout(grp_prof)
        self.profile_lbl = QLabel(self.job.machine_profile.name)
        self.profile_lbl.setStyleSheet("color: #38bdf8; font-weight: 600;")
        self.profile_lbl.setWordWrap(True)
        prof_v.addWidget(self.profile_lbl)
        prof_btns = QHBoxLayout()
        btn_load_prof = QPushButton("Load JSON...")
        btn_save_prof = QPushButton("Save JSON...")
        btn_load_prof.clicked.connect(self._on_load_profile)
        btn_save_prof.clicked.connect(self._on_save_profile)
        prof_btns.addWidget(btn_load_prof)
        prof_btns.addWidget(btn_save_prof)
        prof_v.addLayout(prof_btns)
        plasma_v.addWidget(grp_prof)

        grp_kerf = QGroupBox("Kerf Compensation")
        kform = QFormLayout(grp_kerf)
        self.chk_kerf_enabled = QCheckBox("Enable Kerf Compensation (K)")
        self.chk_kerf_enabled.setChecked(True)
        self.chk_kerf_enabled.toggled.connect(self._on_kerf_toggled)
        self.kerf_spin = QDoubleSpinBox(); self.kerf_spin.setRange(0.0, 20.0); self.kerf_spin.setSingleStep(0.1); self.kerf_spin.setSuffix(" mm")
        kform.addRow(self.chk_kerf_enabled)
        kform.addRow("Kerf Width:", self.kerf_spin)
        plasma_v.addWidget(grp_kerf)

        self.grp_leads = QGroupBox("Lead-In & Lead-Out")
        lform = QFormLayout(self.grp_leads)
        self.leads_mode_note = QLabel("")
        self.leads_mode_note.setWordWrap(True)
        self.leads_mode_note.setStyleSheet("color: #34d399; font-style: italic;")
        self.leads_mode_note.setVisible(False)
        self.lead_in_style = QComboBox(); self.lead_in_style.addItems(["arc", "straight"])
        self.lead_in_len = QDoubleSpinBox(); self.lead_in_len.setRange(0.1, 50.0); self.lead_in_len.setSuffix(" mm")
        self.lead_in_rad = QDoubleSpinBox(); self.lead_in_rad.setRange(0.1, 50.0); self.lead_in_rad.setSuffix(" mm")
        self.chk_rel_hole_leads = QCheckBox("Relative Lead-In for Small Holes")
        self.chk_rel_hole_leads.setChecked(True)
        self.lead_out_chk = QCheckBox("Enable Lead-Out"); self.lead_out_chk.setChecked(True)
        self.lead_out_len = QDoubleSpinBox(); self.lead_out_len.setRange(0.1, 50.0); self.lead_out_len.setSuffix(" mm")
        lform.addRow(self.leads_mode_note)
        lform.addRow("Lead-In Style:", self.lead_in_style)
        lform.addRow("Lead-In Length:", self.lead_in_len)
        lform.addRow("Lead-In Radius:", self.lead_in_rad)
        lform.addRow(self.chk_rel_hole_leads)
        lform.addRow(self.lead_out_chk)
        lform.addRow("Lead-Out Length:", self.lead_out_len)
        plasma_v.addWidget(self.grp_leads)

        btn_apply_plasma = QPushButton("Apply & Regenerate Plasma (F6)")
        btn_apply_plasma.setProperty("accent", "primary")
        btn_apply_plasma.clicked.connect(self._on_apply_plasma)
        plasma_v.addWidget(btn_apply_plasma)
        plasma_v.addStretch(1)
        plasma_scroll.setWidget(plasma_w)
        self.right_tabs.addTab(plasma_scroll, "Plasma")

        # Tab 3: Selected Instance Properties & Live Transform Controls
        prop_w = QWidget()
        prop_v = QVBoxLayout(prop_w)
        self.prop_lbl = QLabel("No instance selected.\n\nClick any part on the sheet to inspect or edit it, or double-click for a transform dialog.")
        self.prop_lbl.setWordWrap(True)
        prop_v.addWidget(self.prop_lbl)

        self.sel_transform_box = QGroupBox("Exact Transform")
        tf_form = QFormLayout(self.sel_transform_box)
        self.sel_x_spin = QDoubleSpinBox(); self.sel_x_spin.setRange(-50000, 50000); self.sel_x_spin.setDecimals(2); self.sel_x_spin.setSuffix(" mm")
        self.sel_y_spin = QDoubleSpinBox(); self.sel_y_spin.setRange(-50000, 50000); self.sel_y_spin.setDecimals(2); self.sel_y_spin.setSuffix(" mm")
        self.sel_rot_spin = QDoubleSpinBox(); self.sel_rot_spin.setRange(-360, 360); self.sel_rot_spin.setDecimals(1); self.sel_rot_spin.setSuffix("°")
        btn_apply_tf = QPushButton("Apply Transform")
        btn_apply_tf.setProperty("accent", "primary")
        btn_apply_tf.clicked.connect(self._on_apply_selected_transform)
        tf_form.addRow("X:", self.sel_x_spin)
        tf_form.addRow("Y:", self.sel_y_spin)
        tf_form.addRow("Rotation:", self.sel_rot_spin)
        tf_form.addRow(btn_apply_tf)
        self.sel_transform_box.setEnabled(False)
        prop_v.addWidget(self.sel_transform_box)

        rot_row = QHBoxLayout()
        self.btn_sel_rot_ccw = QPushButton("↺ -90°")
        self.btn_sel_rot_cw = QPushButton("↻ +90°")
        self.btn_sel_lock = QPushButton("Lock / Unlock")
        self.btn_sel_rot_ccw.clicked.connect(lambda: self._rotate_selected_by(-90.0))
        self.btn_sel_rot_cw.clicked.connect(self._on_rotate_selected)
        self.btn_sel_lock.clicked.connect(self._on_toggle_lock_selected)
        for b in (self.btn_sel_rot_ccw, self.btn_sel_rot_cw, self.btn_sel_lock):
            b.setEnabled(False)
            rot_row.addWidget(b)
        prop_v.addLayout(rot_row)

        self.btn_sel_rot_interactive = QPushButton("⟳ Rotate (Pick Center / Angle)...")
        self.btn_sel_rot_interactive.setToolTip("AutoCAD-style Rotate: pick center of rotation and rotate visually or enter degrees (Ctrl+R)")
        self.btn_sel_rot_interactive.setEnabled(False)
        self.btn_sel_rot_interactive.clicked.connect(self._start_interactive_rotate)
        prop_v.addWidget(self.btn_sel_rot_interactive)

        self.btn_regen_sel = QPushButton("Regenerate Plasma for Selected Only")
        self.btn_regen_sel.setEnabled(False)
        self.btn_regen_sel.clicked.connect(self._on_regen_selected)
        prop_v.addWidget(self.btn_regen_sel)

        self.btn_del_sel = QPushButton("Delete Selected Instance")
        self.btn_del_sel.setProperty("accent", "danger")
        self.btn_del_sel.setEnabled(False)
        self.btn_del_sel.clicked.connect(self._on_delete_selected_instances)
        prop_v.addWidget(self.btn_del_sel)

        prop_v.addStretch(1)
        self.right_tabs.addTab(prop_w, "Selected")

        splitter.addWidget(self.right_tabs)
        splitter.setSizes([380, 770, 330])
        self.setCentralWidget(splitter)

    def _build_statusbar(self) -> None:
        sb = QStatusBar()
        self.setStatusBar(sb)
        self.lbl_coords = QLabel("X: 0.00  Y: 0.00 mm")
        self.lbl_coords.setStyleSheet("color: #38bdf8; font-weight: 600;")
        self.lbl_summary = QLabel()
        sb.addWidget(self.lbl_summary, 1)
        sb.addPermanentWidget(self.lbl_coords)

    def _sync_controls_from_job(self) -> None:
        s = self._current_sheet()
        ns = self.job.nesting_settings
        mp = self.job.machine_profile
        self.sheet_w.setValue(s.width)
        self.sheet_h.setValue(s.height)
        self.sheet_margin.setValue(s.edge_margin)
        self.part_gap.setValue(ns.part_gap)
        self.seed_spin.setValue(ns.seed)
        self.time_limit.setValue(ns.time_limit_s)
        self.chk_hole_nest.setChecked(ns.enable_hole_nesting)
        self.chk_common_line.setChecked(ns.enable_common_line)
        self.chk_microjoints.blockSignals(True)
        self.chk_microjoints.setChecked(ns.enable_microjoints)
        self.chk_microjoints.blockSignals(False)
        self.act_microjoints.blockSignals(True)
        self.act_microjoints.setChecked(ns.enable_microjoints)
        self.act_microjoints.setText("Microjoints: ON" if ns.enable_microjoints else "Microjoints: OFF")
        self.act_microjoints.blockSignals(False)
        self.mj_count_spin.blockSignals(True)
        self.mj_count_spin.setValue(ns.microjoint_count)
        self.mj_count_spin.setEnabled(ns.enable_microjoints)
        self.mj_count_spin.blockSignals(False)
        self.mj_len_spin.blockSignals(True)
        self.mj_len_spin.setValue(ns.microjoint_length)
        self.mj_len_spin.setEnabled(ns.enable_microjoints)
        self.mj_len_spin.blockSignals(False)
        self.chk_heat_spread.setChecked(ns.enable_heat_spread)
        self.chk_marking.setChecked(ns.enable_marking)

        self.profile_lbl.setText(mp.name)
        self.chk_kerf_enabled.blockSignals(True)
        self.chk_kerf_enabled.setChecked(mp.kerf_enabled)
        self.chk_kerf_enabled.blockSignals(False)
        self.act_kerf.blockSignals(True)
        self.act_kerf.setChecked(mp.kerf_enabled)
        self.act_kerf.setText("Kerf: ON" if mp.kerf_enabled else "Kerf: OFF")
        self.act_kerf.blockSignals(False)
        self.kerf_spin.setEnabled(mp.kerf_enabled)
        self.kerf_spin.setValue(mp.kerf_width)
        self.lead_in_style.setCurrentText(mp.lead_in.style.value)
        self.lead_in_len.setValue(mp.lead_in.length)
        self.lead_in_rad.setValue(mp.lead_in.radius)
        self.chk_rel_hole_leads.setChecked(mp.relative_hole_leads)
        self.lead_out_chk.setChecked(mp.lead_out.enabled)
        self.lead_out_len.setValue(mp.lead_out.length)
        self._update_cutting_process_ui()

    def _current_sheet(self) -> Sheet:
        if not self.job.sheets:
            self.job.sheets.append(Sheet(index=1))
        idx = max(0, min(self.current_sheet_index, len(self.job.sheets) - 1))
        return self.job.sheets[idx]

    def _refresh_all(self) -> None:
        self._refresh_parts_table()
        self.layer_panel.set_job(self.job)
        self._refresh_sheet_combo()
        self._refresh_workspace_and_status()
        if self._selected_iid and self._selected_iid in self.job.instances:
            self._update_selected_panel(self._selected_iid)
        else:
            self._on_selection_cleared()

    def _on_layers_changed(self) -> None:
        self._mark_dirty(True)
        self._refresh_workspace_and_status()

    def _refresh_workspace_and_status(self) -> None:
        sheet = self._current_sheet()
        mp = self.job.machine_profile
        ns = self.job.nesting_settings
        kerf_tag = f"ON ({mp.kerf_width:.1f}mm)" if mp.kerf_enabled else "OFF"
        mj_tag = f"ON ({ns.microjoint_count}×{ns.microjoint_length:.1f}mm)" if ns.enable_microjoints else "OFF"
        proc_tag = "LASER (No Leads)" if mp.cutting_process == "laser" else "PLASMA (Leads)"

        if self._all_sheets_overview and len(self.job.sheets) > 1:
            self.workspace.render_all_sheets(self.job)
            self.lbl_summary.setText(
                f"ALL SHEETS OVERVIEW ({len(self.job.sheets)} sheets) | "
                f"Parts: {len(self.job.parts)} | Instances: {len(self.job.instances)} | "
                f"Mode: {proc_tag} | Kerf: {kerf_tag} | Microjoints: {mj_tag} | "
                f"Double-click any sheet to open"
            )
            return

        self._all_sheets_overview = False
        self.workspace.render_job_sheet(self.job, sheet)
        insts = self.job.instances_on_sheet(sheet.id)
        s_area = max(1e-6, sheet.width * sheet.height)
        p_area = sum(self.job.parts[i.source_part_id].net_area for i in insts if i.source_part_id in self.job.parts)
        util = min(100.0, p_area / s_area * 100.0)
        self.lbl_summary.setText(
            f"Sheet {sheet.index}/{len(self.job.sheets)} ({sheet.width:.0f}×{sheet.height:.0f} mm) | "
            f"Parts: {len(self.job.parts)} | Instances: {len(self.job.instances)} | "
            f"Util: {util:.1f}% | Mode: {proc_tag} | Kerf: {kerf_tag} | Microjoints: {mj_tag} | "
            f"View: {self.workspace.geometry_state.value.upper()}"
        )

    def _refresh_sheet_combo(self) -> None:
        if self.current_sheet_index >= len(self.job.sheets):
            self.current_sheet_index = max(0, len(self.job.sheets) - 1)
        if len(self.job.sheets) <= 1:
            self._all_sheets_overview = False

        self.sheet_combo.blockSignals(True)
        self.sheet_combo.clear()
        for s in self.job.sheets:
            n_inst = len(self.job.instances_on_sheet(s.id))
            self.sheet_combo.addItem(f"Sheet {s.index} ({n_inst} parts • {s.width:.0f}×{s.height:.0f})", s.id)
        if len(self.job.sheets) > 1:
            self.sheet_combo.addItem(f"⊞ All Sheets ({len(self.job.sheets)})", "__ALL__")
        if self._all_sheets_overview and len(self.job.sheets) > 1:
            self.sheet_combo.setCurrentIndex(len(self.job.sheets))
        elif 0 <= self.current_sheet_index < self.sheet_combo.count():
            self.sheet_combo.setCurrentIndex(self.current_sheet_index)
        self.sheet_combo.blockSignals(False)

        if hasattr(self, "sheet_tabs"):
            self.sheet_tabs.blockSignals(True)
            while self.sheet_tabs.count() > 0:
                self.sheet_tabs.removeTab(0)
            for s in self.job.sheets:
                insts = self.job.instances_on_sheet(s.id)
                s_area = max(1e-6, s.width * s.height)
                p_area = sum(self.job.parts[i.source_part_id].net_area for i in insts if i.source_part_id in self.job.parts)
                util = min(100.0, p_area / s_area * 100.0)
                self.sheet_tabs.addTab(f"Sheet {s.index} ({len(insts)} • {util:.0f}%)")
            if len(self.job.sheets) > 1:
                self.sheet_tabs.addTab(f"⊞ All Sheets ({len(self.job.sheets)})")
            if self._all_sheets_overview and len(self.job.sheets) > 1:
                self.sheet_tabs.setCurrentIndex(len(self.job.sheets))
            elif 0 <= self.current_sheet_index < self.sheet_tabs.count():
                self.sheet_tabs.setCurrentIndex(self.current_sheet_index)
            self.sheet_tabs.blockSignals(False)
            self.btn_prev_sheet.setEnabled(len(self.job.sheets) > 1)
            self.btn_next_sheet.setEnabled(len(self.job.sheets) > 1)
            self.btn_preview_all.setText(f"⊞ Preview All Sheets ({len(self.job.sheets)})")

    def _refresh_parts_table(self) -> None:
        query = self.parts_search_edit.text().strip().lower() if hasattr(self, "parts_search_edit") else ""
        prev_selected_pids = set(self._selected_part_ids())
        self.parts_table.blockSignals(True)
        self.parts_table.setRowCount(0)
        for sn, part in enumerate(self.job.parts.values(), start=1):
            if query and query not in part.name.lower() and query not in part.material.lower():
                continue
            r = self.parts_table.rowCount()
            self.parts_table.insertRow(r)

            sn_item = QTableWidgetItem(str(sn))
            sn_item.setData(Qt.ItemDataRole.UserRole, part.id)
            sn_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            sn_item.setFlags(sn_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            sn_item.setForeground(QColor(148, 163, 184))
            sn_item.setToolTip("Double-click to zoom to this part on the sheet")
            self.parts_table.setItem(r, 0, sn_item)

            name_item = QTableWidgetItem(part.name)
            name_item.setData(Qt.ItemDataRole.UserRole, part.id)
            self.parts_table.setItem(r, 1, name_item)
            self.parts_table.setItem(r, 2, QTableWidgetItem(str(part.quantity)))
            for col, val in [
                (3, f"{part.width:.2f}"),
                (4, f"{part.height:.2f}"),
                (5, f"{part.net_area:.1f}"),
                (6, f"{part.perimeter:.1f}"),
                (7, part.material),
                (8, f"{part.thickness:.1f}"),
                (9, ",".join(f"{a:.0f}" for a in part.allowed_rotations)),
                (10, part.validation_status),
            ]:
                it = QTableWidgetItem(val)
                if col in (3, 4, 5, 6, 10):
                    it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if col == 10:
                    st = part.validation_status.lower()
                    if st == "valid":
                        it.setForeground(QColor(52, 211, 153))
                    elif st == "warning":
                        it.setForeground(QColor(251, 191, 36))
                    else:
                        it.setForeground(QColor(248, 113, 113))
                self.parts_table.setItem(r, col, it)
            if part.id in prev_selected_pids:
                self.parts_table.selectRow(r)
        self.parts_table.blockSignals(False)
        if hasattr(self, "parts_count_lbl"):
            self.parts_count_lbl.setText(f"{len(self.job.parts)} parts • {len(self.job.instances)} inst")

    def _selected_part_ids(self) -> list[str]:
        pids: list[str] = []
        seen: set[str] = set()
        for idx in self.parts_table.selectionModel().selectedRows():
            it = self.parts_table.item(idx.row(), 0)
            if it:
                pid = it.data(Qt.ItemDataRole.UserRole)
                if pid and pid not in seen:
                    seen.add(pid)
                    pids.append(pid)
        return pids

    def _select_parts_in_table(self, part_ids: list[str]) -> None:
        """Select and scroll to matching part row(s) in Parts table without triggering canvas loop."""
        target = set(part_ids)
        self._syncing_selection = True
        self.parts_table.blockSignals(True)
        try:
            sm = self.parts_table.selectionModel()
            sm.clearSelection()
            first_item = None
            for r in range(self.parts_table.rowCount()):
                it = self.parts_table.item(r, 0)
                if it and it.data(Qt.ItemDataRole.UserRole) in target:
                    row_idx = self.parts_table.model().index(r, 0)
                    sm.select(
                        row_idx,
                        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
                    )
                    if first_item is None:
                        first_item = it
            if first_item is not None:
                self.parts_table.scrollToItem(first_item)
        finally:
            self.parts_table.blockSignals(False)
            self._syncing_selection = False

    def _on_parts_table_selection_changed(self) -> None:
        """When user selects part(s) in the Parts list, select their nested instance(s) on the canvas."""
        if self._syncing_selection:
            return
        pids = self._selected_part_ids()
        if not pids:
            return
        pid_set = set(pids)

        self._syncing_selection = True
        try:
            # Find matching instances on the current sheet first
            sheet = self._current_sheet()
            matching = [
                inst.id
                for inst in self.job.instances_on_sheet(sheet.id)
                if inst.source_part_id in pid_set
            ]

            # If in All Sheets overview or part is nested on another sheet, switch to the sheet holding it
            if self._all_sheets_overview or not matching:
                for s_idx, s in enumerate(self.job.sheets):
                    cand = [
                        inst.id
                        for inst in self.job.instances_on_sheet(s.id)
                        if inst.source_part_id in pid_set
                    ]
                    if cand:
                        if self._all_sheets_overview or s_idx != self.current_sheet_index:
                            self._all_sheets_overview = False
                            self.current_sheet_index = s_idx
                            self._on_sim_stop()
                            self._refresh_sheet_combo()
                            self._refresh_workspace_and_status()
                            self.workspace.fit_sheet()
                        matching = cand
                        sheet = s
                        break

            if matching:
                self.workspace.select_instances(matching, emit_signal=False)
                if self.workspace.rotate_stage == "select_part":
                    self.workspace.start_rotate_mode(matching)
                if len(matching) == 1:
                    self._update_selected_panel(matching[0])
                    self.layer_panel.select_instance_row(matching[0])
                else:
                    self._update_multi_selected_panel(matching)
                part_names = [self.job.parts[p].name for p in pids if p in self.job.parts]
                label = part_names[0] if len(part_names) == 1 else f"{len(part_names)} parts"
                self.statusBar().showMessage(
                    f"Selected '{label}' ({len(matching)} instance(s) on Sheet {sheet.index}).",
                    4000,
                )
            else:
                self.workspace.clear_selection()
        finally:
            self._syncing_selection = False

    def _on_parts_table_double_clicked(self, row: int, col: int) -> None:
        # Double-clicking read-only columns (#, W, H, Area, Perim, Status) zooms directly to that part on sheet
        if col not in (0, 3, 4, 5, 6, 10):
            return
        it = self.parts_table.item(row, 0)
        if not it:
            return
        pid = it.data(Qt.ItemDataRole.UserRole)
        if not pid:
            return
        matching = [
            inst.id
            for inst in self.job.instances_on_sheet(self._current_sheet().id)
            if inst.source_part_id == pid
        ]
        if matching:
            self.workspace.zoom_to_instances(matching)

    def _adjust_selected_part_qty(self, delta: int) -> None:
        pid = self._selected_part_id()
        if not pid or pid not in self.job.parts:
            QMessageBox.information(self, "Part Quantity", "Select a part in the Parts table first.")
            return
        part = self.job.parts[pid]
        new_qty = max(0, part.quantity + delta)
        if new_qty == part.quantity:
            return
        update_part_quantity(self.job, pid, new_qty)
        self._mark_dirty(True)
        self._refresh_all()
        self.statusBar().showMessage(f"Updated '{part.name}' quantity to {new_qty}.", 3000)

    def _selected_part_id(self) -> Optional[str]:
        row = self.parts_table.currentRow()
        if row < 0:
            return None
        it = self.parts_table.item(row, 0)
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    # --- Context Menus ---

    def _on_workspace_context_menu(self, global_pos: QPoint, iid: Optional[str]) -> None:
        menu = QMenu(self)
        if iid and iid in self.job.instances:
            inst = self.job.instances[iid]
            layer = self.job.layers.get(inst.layer_id)
            header = menu.addAction(f"Part: {layer.name if layer else iid}")
            header.setEnabled(False)
            menu.addSeparator()
            menu.addAction("Edit Position & Rotation... (Double-Click)", lambda: self._on_edit_instance_dialog(iid))
            menu.addAction("Rotate (Pick Center / Angle)... (Ctrl+R)", self._start_interactive_rotate)
            menu.addAction("Rotate +90° (R)", self._on_rotate_selected)
            menu.addAction("Rotate -90° (Shift+R)", lambda: self._rotate_selected_by(-90.0))
            menu.addAction("Rotate by Angle Dialog...", self._on_rotate_custom)
            menu.addSeparator()
            menu.addAction("Unlock Instance (L)" if inst.locked else "Lock Instance (L)", self._on_toggle_lock_selected)
            menu.addAction("Regenerate Plasma for Selected", self._on_regen_selected)
            menu.addAction("Zoom to Instance", lambda: self.workspace.zoom_to_instance(iid))
            menu.addSeparator()
            menu.addAction("Isolate Layer", lambda: self._isolate_instance_from_canvas(iid))
            menu.addAction("Change Layer Color...", lambda: self._color_instance_from_canvas(iid))
            menu.addAction("Show All Layers", self._show_all_layers_from_canvas)
            menu.addSeparator()
            menu.addAction("Delete Instance... (Del)", self._on_delete_selected_instances)
        else:
            menu.addAction("Import DXF Part(s)... (Ctrl+I)", self._on_import_dxf)
            menu.addAction("Rotate Part (Pick Center / Angle)... (Ctrl+R)", self._start_interactive_rotate)
            menu.addAction("Sheet & Spacing Setup... (Ctrl+Shift+P)", self._on_sheet_setup_dialog)
            menu.addSeparator()
            menu.addAction("Auto Nest (F5)", self._on_nest)
            menu.addAction("Prepare Plasma (F6)", self._on_plasma_prep)
            menu.addAction("Export DXF & Job Card... (Ctrl+E)", self._on_export_dxf)
            menu.addSeparator()
            menu.addAction("Fit Sheet (F)", self.workspace.fit_sheet)
            menu.addAction("Show All Layers", self._show_all_layers_from_canvas)
            menu.addAction("Save Job (Ctrl+S)", self._on_save_job)
        menu.exec(global_pos)

    def _isolate_instance_from_canvas(self, iid: str) -> None:
        isolate_instance(self.job, iid)
        self._mark_dirty(True)
        self._refresh_all()

    def _color_instance_from_canvas(self, iid: str) -> None:
        layer = self.job.get_layer_for_instance(iid)
        init = QColor(*layer.color_rgb) if layer else QColor(0, 200, 255)
        col = QColorDialog.getColor(init, self, "Select Layer Color")
        if col.isValid():
            set_instance_color(self.job, iid, (col.red(), col.green(), col.blue()))
            self._mark_dirty(True)
            self._refresh_all()

    def _show_all_layers_from_canvas(self) -> None:
        show_all_instances(self.job)
        self._mark_dirty(True)
        self._refresh_all()

    def _on_parts_context_menu(self, pos: QPoint) -> None:
        menu = QMenu(self)
        pid = self._selected_part_id()
        menu.addAction("Import DXF Part(s)... (Ctrl+I)", self._on_import_dxf)
        if pid and pid in self.job.parts:
            part = self.job.parts[pid]
            menu.addSeparator()
            menu.addAction(f"Set Quantity for '{part.name}'...", lambda: self._on_set_part_qty_dialog(pid))
            menu.addAction("Select Face / Contours...", lambda: self._on_select_part_face(pid))
            menu.addAction("Repair Part Geometry", self._on_repair_part)
            menu.addAction("Duplicate Part (Ctrl+D)", self._on_duplicate_part)
            menu.addAction("Remove Part...", self._on_remove_part)
        menu.exec(self.parts_table.viewport().mapToGlobal(pos))

    def _on_set_part_qty_dialog(self, pid: str) -> None:
        part = self.job.parts.get(pid)
        if not part:
            return
        qty, ok = QInputDialog.getInt(
            self,
            "Part Quantity",
            f"Enter quantity for '{part.name}':",
            part.quantity,
            0,
            9999,
        )
        if ok:
            update_part_quantity(self.job, pid, qty)
            self._mark_dirty(True)
            self._refresh_all()

    def _on_select_part_face(self, pid: str) -> None:
        import copy

        part = self.job.parts.get(pid)
        if not part:
            return
        dlg = PartFaceSelectDialog(part, self)
        if dlg.exec() != PartFaceSelectDialog.DialogCode.Accepted or not dlg.selected_contour_ids:
            return
        # Restore full untouched contour list first so user can re-include previously hidden contours too
        if part.untouched_contours:
            part.contours = copy.deepcopy(part.untouched_contours)
        filter_part_contours(part, dlg.selected_contour_ids, update_untouched=False)
        has_plasma = False
        for inst in self.job.instances.values():
            if inst.source_part_id == pid:
                if inst.kerf_contours or inst.leads:
                    has_plasma = True
                inst.kerf_contours.clear()
                inst.leads.clear()
                inst.microjoints.clear()
                inst.cut_ops.clear()
                apply_instance_transform(self.job, inst.id, inst.transform)
        if has_plasma:
            prepare_job_plasma(self.job)
        self._mark_dirty(True)
        self._refresh_all()
        self.statusBar().showMessage(
            f"Updated '{part.name}' to keep {len(part.contours)} selected face contour(s).",
            5000,
        )

    # --- File Actions ---

    def _on_new_job(self) -> None:
        if not self._confirm_discard_or_save("starting a new job"):
            return
        self.job = Job(name="UntitledJob")
        default_prof = Path("profiles/example_plasma.json")
        if default_prof.is_file():
            try:
                self.job.machine_profile = load_machine_profile(default_prof)
            except Exception:
                pass
        self.current_sheet_index = 0
        self.cmd_stack.clear()
        self._selected_iid = None
        self._mark_dirty(False)
        self._sync_controls_from_job()
        self._refresh_all()
        self.workspace.fit_sheet()
        self.statusBar().showMessage("Started new job.", 4000)

    def _open_job_path(self, fp: str) -> None:
        if not self._confirm_discard_or_save("opening another job"):
            return
        try:
            self.job = load_job(fp)
        except Exception as exc:
            QMessageBox.critical(self, "Open Job Failed", f"Could not open job file:\n{fp}\n\n{exc}")
            return
        self.current_sheet_index = 0
        self.cmd_stack.clear()
        self._selected_iid = None
        self._mark_dirty(False)
        self._sync_controls_from_job()
        self._refresh_all()
        self.workspace.fit_sheet()
        self.statusBar().showMessage(f"Opened job: {fp}", 5000)

    def _on_open_job(self) -> None:
        fp, _ = QFileDialog.getOpenFileName(self, "Open Job", "", "Nest Jobs (*.nestjob)")
        if fp:
            self._open_job_path(fp)

    def _on_save_job(self) -> bool:
        """Save directly to current .nestjob file if already saved/opened; otherwise prompt with Save As dialog."""
        self._sync_settings_to_job()
        fp = self.job.file_path
        if not fp:
            return self._on_save_job_as()
        try:
            save_job_atomic(self.job, fp)
        except Exception as exc:
            QMessageBox.critical(self, "Save Failed", f"Could not save job:\n{fp}\n\n{exc}")
            return False
        self._mark_dirty(False)
        self.statusBar().showMessage(f"Saved '{Path(fp).name}' -> {fp}", 5000)
        return True

    def _on_save_job_as(self) -> bool:
        self._sync_settings_to_job()
        if self.job.file_path:
            start_path = str(Path(self.job.file_path))
        else:
            base_dir = Path(self._last_save_dir) if self._last_save_dir else Path.cwd()
            if self.job.name and self.job.name.strip() and self.job.name.strip() != "UntitledJob":
                start_path = str(base_dir / f"{self.job.name.strip()}.nestjob")
            else:
                # Leave file name blank on first save so user always picks folder & enters a real name
                start_path = str(base_dir) + "\\"

        fp, _ = QFileDialog.getSaveFileName(
            self,
            "Save Nest Job As",
            start_path,
            "PlasmaNest Job (*.nestjob);;All Files (*)",
        )
        if not fp:
            return False
        target = Path(fp)
        if target.suffix.lower() != ".nestjob":
            target = target.with_suffix(".nestjob")
        fp = str(target)
        try:
            self.job.name = target.stem
            save_job_atomic(self.job, fp)
        except Exception as exc:
            QMessageBox.critical(self, "Save Failed", f"Could not save job:\n{fp}\n\n{exc}")
            return False
        self._last_save_dir = str(target.parent)
        self._mark_dirty(False)
        self.statusBar().showMessage(f"Saved nest job to {fp}", 5000)
        msg = QMessageBox(self)
        msg.setIcon(QMessageBox.Icon.Information)
        msg.setWindowTitle("Nest Job Saved")
        msg.setText(f"Saved '{target.name}' successfully!")
        msg.setInformativeText(f"Location: {fp}")
        open_btn = msg.addButton("Open Folder", QMessageBox.ButtonRole.ActionRole)
        msg.addButton(QMessageBox.StandardButton.Ok)
        msg.exec()
        if msg.clickedButton() is open_btn:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.parent.resolve())))
        return True

    def _on_rename_job(self) -> None:
        name, ok = QInputDialog.getText(self, "Rename Job", "Enter new job name:", text=self.job.name)
        if ok and name.strip():
            self.job.name = name.strip()
            self._mark_dirty(True)
            self.statusBar().showMessage(f"Job renamed to '{self.job.name}'.", 4000)

    def _on_autosave(self) -> None:
        if self.job.parts:
            try:
                self.recovery.write_autosave(self.job)
            except Exception as exc:
                self.recovery.log_error("autosave", exc)

    def _import_dxf_files(self, files: list[str]) -> None:
        added = 0
        for f in files:
            try:
                dlg = ImportPreviewDialog(f, self)
            except Exception as exc:
                QMessageBox.critical(self, "DXF Import Error", f"Failed to read '{Path(f).name}':\n{exc}")
                continue
            if dlg.exec() == ImportPreviewDialog.DialogCode.Accepted and dlg.part is not None:
                add_part_to_job(self.job, dlg.part)
                added += 1
        if added > 0:
            self._mark_dirty(True)
            self._refresh_all()
            self.workspace.fit_sheet()
            self.statusBar().showMessage(f"Imported {added} DXF part(s). Press F5 to Auto Nest.", 5000)

    def _on_import_dxf(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Import DXF Part(s)", "", "DXF Files (*.dxf)")
        if files:
            self._import_dxf_files(files)

    # --- Parts table operations ---

    def _on_part_table_edited(self, item: QTableWidgetItem) -> None:
        row = item.row()
        id_item = self.parts_table.item(row, 0)
        if not id_item:
            return
        pid = id_item.data(Qt.ItemDataRole.UserRole)
        if pid not in self.job.parts:
            return
        col = item.column()
        if col == 1:
            rename_part(self.job, pid, item.text())
        elif col == 2:
            try:
                update_part_quantity(self.job, pid, max(0, int(item.text())))
            except ValueError:
                pass
        elif col == 7:
            self.job.parts[pid].material = item.text()
        elif col == 8:
            try:
                self.job.parts[pid].thickness = float(item.text())
            except ValueError:
                pass
        self._mark_dirty(True)
        self._refresh_all()

    def _on_repair_part(self) -> None:
        pid = self._selected_part_id()
        if not pid or pid not in self.job.parts:
            QMessageBox.information(self, "Repair Part", "Select a part in the Parts table first.")
            return
        part = self.job.parts[pid]
        repair_part(part, ["remove_zero_length", "remove_duplicates", "close_small_gaps"])
        rec = part.repair_history[-1]
        has_plasma = False
        for inst in self.job.instances.values():
            if inst.source_part_id == pid:
                if inst.kerf_contours or inst.leads:
                    has_plasma = True
                inst.kerf_contours.clear()
                inst.leads.clear()
                inst.cut_ops.clear()
                apply_instance_transform(self.job, inst.id, inst.transform)
        if has_plasma:
            prepare_job_plasma(self.job)
        self._mark_dirty(True)
        self._refresh_all()
        QMessageBox.information(
            self,
            "Part Repaired",
            f"Repaired '{part.name}' (removed duplicates, zero-length entities, and closed small gaps).\n\n"
            f"Before: {rec.before_summary}\nAfter:  {rec.after_summary}\n\n"
            f"Status: {part.validation_status.upper()}",
        )

    def _on_duplicate_part(self) -> None:
        pid = self._selected_part_id()
        if not pid:
            QMessageBox.information(self, "Duplicate Part", "Select a part in the Parts table first.")
            return
        duplicate_part(self.job, pid)
        self._mark_dirty(True)
        self._refresh_all()
        self.statusBar().showMessage("Part duplicated.", 3000)

    def _on_remove_part(self) -> None:
        pid = self._selected_part_id()
        if not pid or pid not in self.job.parts:
            QMessageBox.information(self, "Remove Part", "Select a part in the Parts table first.")
            return
        part = self.job.parts[pid]
        ans = QMessageBox.question(
            self,
            "Remove Part",
            f"Remove '{part.name}' and all its instances from the job?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            remove_part(self.job, pid)
            self._mark_dirty(True)
            self._refresh_all()
            self.statusBar().showMessage(f"Removed part '{part.name}'.", 4000)

    # --- Sheet & Nesting ---

    def _on_sheet_preset_selected(self) -> None:
        data = self.sheet_preset_combo.currentData()
        if data is not None:
            pw, ph = data
            self.sheet_w.setValue(pw)
            self.sheet_h.setValue(ph)
            self._on_apply_settings()

    def _on_sheet_setup_dialog(self) -> None:
        s = self._current_sheet()
        dlg = SheetSetupDialog(s.width, s.height, s.edge_margin, self.job.nesting_settings.part_gap, self)
        if dlg.exec() == SheetSetupDialog.DialogCode.Accepted:
            self.sheet_w.setValue(dlg.w_spin.value())
            self.sheet_h.setValue(dlg.h_spin.value())
            self.sheet_margin.setValue(dlg.margin_spin.value())
            self.part_gap.setValue(dlg.gap_spin.value())
            self._on_apply_settings()

    def _sync_settings_to_job(self) -> None:
        """Push all current Sheet/Nesting/Microjoint UI values into self.job."""
        s = self._current_sheet()
        s.width = self.sheet_w.value()
        s.height = self.sheet_h.value()
        s.edge_margin = self.sheet_margin.value()
        ns = self.job.nesting_settings
        ns.sheet_edge_margin = s.edge_margin
        ns.part_gap = self.part_gap.value()
        ns.seed = self.seed_spin.value()
        ns.time_limit_s = self.time_limit.value()
        ns.enable_hole_nesting = self.chk_hole_nest.isChecked()
        ns.enable_common_line = self.chk_common_line.isChecked()
        ns.enable_microjoints = self.chk_microjoints.isChecked()
        ns.microjoint_count = self.mj_count_spin.value()
        ns.microjoint_length = self.mj_len_spin.value()
        ns.enable_heat_spread = self.chk_heat_spread.isChecked()
        ns.enable_marking = self.chk_marking.isChecked()

    def _has_cutting_geometry(self) -> bool:
        return any(
            i.sheet_id is not None and (i.kerf_contours or i.leads or i.microjoints)
            for i in self.job.instances.values()
        )

    def _on_apply_settings(self) -> None:
        self._sync_settings_to_job()
        s = self._current_sheet()
        if self._has_cutting_geometry():
            prepare_job_plasma(self.job)
        self._mark_dirty(True)
        self._refresh_all()
        self.workspace.fit_sheet()
        self.statusBar().showMessage(f"Applied sheet settings ({s.width:.0f}×{s.height:.0f} mm).", 4000)

    def _on_microjoints_toggled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        ns = self.job.nesting_settings
        ns.enable_microjoints = enabled
        ns.microjoint_count = self.mj_count_spin.value()
        ns.microjoint_length = self.mj_len_spin.value()

        self.chk_microjoints.blockSignals(True)
        self.chk_microjoints.setChecked(enabled)
        self.chk_microjoints.blockSignals(False)
        self.act_microjoints.blockSignals(True)
        self.act_microjoints.setChecked(enabled)
        self.act_microjoints.setText("Microjoints: ON" if enabled else "Microjoints: OFF")
        self.act_microjoints.blockSignals(False)
        self.mj_count_spin.setEnabled(enabled)
        self.mj_len_spin.setEnabled(enabled)
        self._mark_dirty(True)

        if any(i.sheet_id is not None for i in self.job.instances.values()):
            if self._has_cutting_geometry() or enabled:
                self._on_plasma_prep(show_dialog=False)
                self.statusBar().showMessage(
                    f"Microjoints {'ENABLED' if enabled else 'REMOVED'} across all placed parts.",
                    4500,
                )
                return
        for inst in self.job.instances.values():
            if not enabled:
                inst.microjoints.clear()
        self._refresh_workspace_and_status()
        self.statusBar().showMessage(f"Microjoints {'enabled' if enabled else 'disabled'}.", 3500)

    def _on_microjoint_params_changed(self) -> None:
        ns = self.job.nesting_settings
        ns.microjoint_count = self.mj_count_spin.value()
        ns.microjoint_length = self.mj_len_spin.value()
        if ns.enable_microjoints and self._has_cutting_geometry():
            self._on_plasma_prep(show_dialog=False)
            self.statusBar().showMessage(
                f"Updated microjoints ({ns.microjoint_count} × {ns.microjoint_length:.1f} mm).",
                3500,
            )

    def _on_nest(self) -> None:
        if not self.job.instances:
            QMessageBox.information(self, "Auto Nest", "Import at least one DXF part (Ctrl+I) before nesting.")
            return
        self._on_apply_settings()
        try:
            self.recovery.create_backup(self.job, "nest")
        except Exception:
            pass
        self._pre_nest_snapshot = self.job.to_dict()
        self._worker = NestingWorker(self.job)
        self._worker.start()

        self._progress_dlg = QProgressDialog("Nesting parts...", "Cancel", 0, 100, self)
        self._progress_dlg.setWindowTitle("Auto Nesting Progress")
        self._progress_dlg.setWindowModality(Qt.WindowModality.WindowModal)
        self._progress_dlg.setAutoClose(False)
        self._progress_dlg.setAutoReset(False)
        self._progress_dlg.canceled.connect(self._on_cancel_nest)
        self._progress_dlg.show()

        self._worker_timer = QTimer(self)
        self._worker_timer.timeout.connect(self._poll_nesting_worker)
        self._worker_timer.start(80)

    def _on_cancel_nest(self) -> None:
        if self._worker:
            self._worker.cancel()

    def _poll_nesting_worker(self) -> None:
        if self._worker is None:
            return
        prog = self._worker.poll_progress()
        if prog and self._progress_dlg:
            self._progress_dlg.setValue(min(99, prog[0]))
            self._progress_dlg.setLabelText(prog[1])

        got = self._worker.try_get_result()
        if got is None and self._worker.is_alive():
            return

        if self._worker_timer:
            self._worker_timer.stop()
        if self._progress_dlg:
            try:
                self._progress_dlg.canceled.disconnect(self._on_cancel_nest)
            except Exception:
                pass
            self._progress_dlg.setValue(100)
            self._progress_dlg.close()
            self._progress_dlg = None

        if got is None:
            try:
                got = self._worker.get_result(timeout=1.0)
            except Exception as exc:
                QMessageBox.critical(self, "Nesting Error", f"Nesting worker exited unexpectedly: {exc}")
                self._worker = None
                return

        res, new_job = got
        self._worker = None
        if res.cancelled:
            self.statusBar().showMessage("Nesting cancelled — project unchanged.", 5000)
            return
        if not res.success or new_job is None:
            QMessageBox.warning(self, "Nesting Failed", "\n".join(res.errors) or "Nesting failed; project unchanged.")
            return
        # Apply active Laser/Plasma cutting defaults automatically while nesting
        new_job.machine_profile.cutting_process = self.job.machine_profile.cutting_process
        if new_job.machine_profile.cutting_process == "laser":
            new_job.machine_profile.lead_in.enabled = False
            new_job.machine_profile.lead_out.enabled = False
        else:
            new_job.machine_profile.lead_in.enabled = True
            new_job.machine_profile.lead_out.enabled = True
        prepare_job_plasma(new_job)

        after_snap = new_job.to_dict()
        cmd = JobSnapshotCommand(self._pre_nest_snapshot, after_snap, "Auto Nest")
        self.cmd_stack.execute(self.job, cmd)
        self.state_combo.blockSignals(True)
        self.state_combo.setCurrentIndex(1)  # Show CUTTING view with Laser/Plasma defaults applied
        self.state_combo.blockSignals(False)
        self.workspace.set_geometry_state(GeometryState.CUTTING)
        self._mark_dirty(True)
        self._sync_controls_from_job()
        self._refresh_all()
        self.workspace.fit_sheet()
        is_laser = self.job.machine_profile.cutting_process == "laser"
        proc_msg = (
            "Process: LASER — No lead-in / lead-out generated (clean closed profiles)."
            if is_laser
            else "Process: PLASMA — Lead-in & lead-out generated automatically."
        )
        summary = (
            f"Nested {res.placed_count}/{res.required_count} instance(s) across "
            f"{res.sheets_used} sheet(s) in {res.elapsed_s:.2f}s."
        )
        self.statusBar().showMessage(f"{summary} {proc_msg}", 7000)
        msg = QMessageBox(self)
        msg.setIcon(QMessageBox.Icon.Information)
        msg.setWindowTitle("Auto Nest Complete")
        msg.setText(summary)
        msg.setInformativeText(f"{proc_msg}\n\nReady to export: Press Ctrl+E to Export DXF.")
        preview_btn = None
        if len(self.job.sheets) > 1:
            preview_btn = msg.addButton(
                f"Preview All {len(self.job.sheets)} Sheets",
                QMessageBox.ButtonRole.ActionRole,
            )
        msg.addButton(QMessageBox.StandardButton.Ok)
        msg.exec()
        if preview_btn is not None and msg.clickedButton() is preview_btn:
            self._on_preview_all_sheets()

    # --- Cutting Process (Laser / Plasma), Plasma Prep & Validation ---

    def _update_cutting_process_ui(self) -> None:
        is_laser = getattr(self.job.machine_profile, "cutting_process", "plasma") == "laser"
        self.act_cutting_process.setText("Mode: Laser" if is_laser else "Mode: Plasma")
        if hasattr(self, "_tb"):
            btn = self._tb.widgetForAction(self.act_cutting_process)
            if btn is not None:
                btn.setProperty("accent", "primary" if is_laser else "amber")
                btn.style().unpolish(btn)
                btn.style().polish(btn)
        if hasattr(self, "process_status_lbl"):
            if is_laser:
                self.process_status_lbl.setText("⚡ LASER — No Lead-In / Lead-Out required (clean closed contours)")
                self.process_status_lbl.setStyleSheet("color: #34d399; font-weight: 600;")
            else:
                self.process_status_lbl.setText("🔥 PLASMA — Lead-In & Lead-Out required (applied automatically)")
                self.process_status_lbl.setStyleSheet("color: #fbbf24; font-weight: 600;")
        if hasattr(self, "leads_mode_note"):
            self.leads_mode_note.setText("Laser mode active — Lead-In and Lead-Out are skipped automatically.")
            self.leads_mode_note.setVisible(is_laser)
            for w in (
                self.lead_in_style,
                self.lead_in_len,
                self.lead_in_rad,
                self.chk_rel_hole_leads,
                self.lead_out_chk,
                self.lead_out_len,
            ):
                w.setEnabled(not is_laser)

    def _on_choose_cutting_process(self) -> None:
        cur = getattr(self.job.machine_profile, "cutting_process", "plasma")
        dlg = CuttingProcessDialog(cur, self)
        if dlg.exec() != CuttingProcessDialog.DialogCode.Accepted:
            return
        self._apply_cutting_process(dlg.selected_process)

    def _apply_cutting_process(self, process: str) -> None:
        proc = "laser" if str(process).strip().lower() == "laser" else "plasma"
        mp = self.job.machine_profile
        mp.cutting_process = proc
        if proc == "laser":
            mp.lead_in.enabled = False
            mp.lead_out.enabled = False
        else:
            mp.lead_in.enabled = True
            mp.lead_out.enabled = True
        self.lead_out_chk.blockSignals(True)
        self.lead_out_chk.setChecked(mp.lead_out.enabled)
        self.lead_out_chk.blockSignals(False)
        self._update_cutting_process_ui()
        self._mark_dirty(True)

        if any(i.sheet_id is not None for i in self.job.instances.values()):
            self._on_plasma_prep(show_dialog=False)
        else:
            self._refresh_workspace_and_status()

        if proc == "laser":
            self.statusBar().showMessage("Switched to LASER mode — no lead-in / lead-out required.", 5000)
        else:
            self.statusBar().showMessage("Switched to PLASMA mode — lead-in & lead-out enabled by default.", 5000)

    def _on_kerf_toggled(self, enabled: bool) -> None:
        self.job.machine_profile.kerf_enabled = bool(enabled)
        self.chk_kerf_enabled.blockSignals(True)
        self.chk_kerf_enabled.setChecked(enabled)
        self.chk_kerf_enabled.blockSignals(False)
        self.act_kerf.blockSignals(True)
        self.act_kerf.setChecked(enabled)
        self.act_kerf.setText("Kerf: ON" if enabled else "Kerf: OFF")
        self.act_kerf.blockSignals(False)
        self.kerf_spin.setEnabled(enabled)
        self._mark_dirty(True)
        if any(i.sheet_id is not None for i in self.job.instances.values()):
            self._on_plasma_prep(show_dialog=False)

    def _on_apply_plasma(self) -> None:
        self._sync_settings_to_job()
        mp = self.job.machine_profile
        mp.kerf_enabled = self.chk_kerf_enabled.isChecked()
        mp.kerf_width = self.kerf_spin.value()
        mp.lead_in.style = LeadStyle(self.lead_in_style.currentText())
        mp.lead_in.length = self.lead_in_len.value()
        mp.lead_in.radius = self.lead_in_rad.value()
        mp.relative_hole_leads = self.chk_rel_hole_leads.isChecked()
        if mp.cutting_process == "laser":
            mp.lead_in.enabled = False
            mp.lead_out.enabled = False
        else:
            mp.lead_in.enabled = True
            mp.lead_out.enabled = self.lead_out_chk.isChecked()
        mp.lead_out.length = self.lead_out_len.value()
        self._mark_dirty(True)
        self._on_plasma_prep(show_dialog=True)

    def _on_plasma_prep(self, show_dialog: bool = True) -> None:
        self._sync_settings_to_job()
        if not any(i.sheet_id is not None for i in self.job.instances.values()):
            QMessageBox.information(self, "Cutting Prep", "Place or Auto Nest (F5) parts onto a sheet first.")
            return
        issues, ops = prepare_job_plasma(self.job)
        self.state_combo.setCurrentIndex(1)  # Switch to CUTTING view
        self.workspace.set_geometry_state(GeometryState.CUTTING)
        self._mark_dirty(True)
        self._refresh_all()
        mp = self.job.machine_profile
        proc_str = "LASER (No Leads)" if mp.cutting_process == "laser" else "PLASMA (Leads Required)"
        msg = f"{proc_str} prep complete: {len(ops)} CutOps generated, {len(issues)} warning/error(s)."
        self.statusBar().showMessage(msg, 6000)
        if show_dialog:
            kerf_str = f"ON ({mp.kerf_width:.2f} mm)" if mp.kerf_enabled else "OFF"
            ns = self.job.nesting_settings
            mj_str = f"ON ({ns.microjoint_count} × {ns.microjoint_length:.1f} mm)" if ns.enable_microjoints else "OFF"
            QMessageBox.information(
                self,
                "Cutting Preparation Complete",
                f"Process: {proc_str}\n"
                f"Generated {len(ops)} cut operation(s).\n"
                f"Kerf: {kerf_str}  |  Microjoints: {mj_str}\n"
                f"Warnings/Issues: {len(issues)}\n\n"
                "View switched to CUTTING state. Press Ctrl+E to export DXF.",
            )

    def _on_validate(self) -> None:
        errs = []
        for s in self.job.sheets:
            errs.extend(validate_sheet_placements(self.job, s))
        if not errs:
            QMessageBox.information(self, "Validation Passed", "Zero overlaps and zero out-of-bounds placements across all sheets.")
        else:
            QMessageBox.warning(self, "Validation Issues", "\n".join(errs[:25]))

    def _on_export_dxf(self) -> None:
        dlg = ExportDxfDialog(self.job, self)
        dlg.exec()

    def _on_export_reports(self) -> None:
        from core.layers import sanitize_part_name

        choice, ok = QInputDialog.getItem(
            self,
            "Export Report / Job Card",
            "Choose report format:",
            ["Both CSV & PDF Job Card", "PDF Job Card Only", "CSV Report Only"],
            0,
            False,
        )
        if not ok:
            return
        base_dir = (
            Path(self.job.file_path).parent
            if self.job.file_path
            else (Path(self._last_save_dir) if self._last_save_dir else Path.cwd())
        )
        named = self.job.name.strip() if (self.job.name and self.job.name.strip() != "UntitledJob") else ""
        if "PDF" in choice and "CSV" not in choice:
            start = str(base_dir / f"{sanitize_part_name(named)}_JobCard.pdf") if named else str(base_dir) + "\\"
            fp, _ = QFileDialog.getSaveFileName(self, "Save PDF Job Card", start, "PDF Files (*.pdf);;All Files (*)")
        elif "CSV" in choice and "PDF" not in choice:
            start = str(base_dir / f"{sanitize_part_name(named)}_report.csv") if named else str(base_dir) + "\\"
            fp, _ = QFileDialog.getSaveFileName(self, "Save CSV Report", start, "CSV Files (*.csv);;All Files (*)")
        else:
            start = str(base_dir / f"{sanitize_part_name(named)}_JobCard.pdf") if named else str(base_dir) + "\\"
            fp, _ = QFileDialog.getSaveFileName(
                self,
                "Choose Folder & Base File Name for Reports",
                start,
                "PDF / CSV Reports (*.pdf *.csv);;All Files (*)",
            )
        if not fp:
            return
        target = Path(fp)
        out_dir = target.parent
        stem = target.stem
        for suffix in ("_JobCard", "_report"):
            if stem.lower().endswith(suffix.lower()) and len(stem) > len(suffix):
                stem = stem[: -len(suffix)]
        safe_stem = sanitize_part_name(stem)
        self._last_save_dir = str(out_dir)

        rep = build_job_report(self.job)
        saved = []
        if "CSV" in choice:
            csv_path = target.with_suffix(".csv") if ("PDF" not in choice) else (out_dir / f"{safe_stem}_report.csv")
            csv_p = export_report_csv(rep, csv_path)
            saved.append(str(csv_p))
        if "PDF" in choice:
            pdf_path = target.with_suffix(".pdf") if ("CSV" not in choice) else (out_dir / f"{safe_stem}_JobCard.pdf")
            pdf_p = export_report_pdf(rep, pdf_path, job=self.job)
            saved.append(str(pdf_p))
        if saved:
            QMessageBox.information(self, "Reports Exported", "Saved:\n" + "\n".join(saved))

    def _on_load_profile(self) -> None:
        fp, _ = QFileDialog.getOpenFileName(self, "Load Machine Profile", "profiles", "JSON (*.json)")
        if fp:
            try:
                self.job.machine_profile = load_machine_profile(fp)
            except Exception as exc:
                QMessageBox.critical(self, "Profile Error", f"Failed to load profile:\n{exc}")
                return
            self._mark_dirty(True)
            self._sync_controls_from_job()
            QMessageBox.information(self, "Profile Loaded", f"Loaded machine profile: {self.job.machine_profile.name}")

    def _on_save_profile(self) -> None:
        fp, _ = QFileDialog.getSaveFileName(self, "Save Machine Profile", "profiles/custom_plasma.json", "JSON (*.json)")
        if fp:
            save_machine_profile(self.job.machine_profile, fp)
            QMessageBox.information(self, "Profile Saved", f"Saved machine profile to:\n{fp}")

    # --- Undo / Redo & Instance Editing ---

    def _on_undo(self) -> None:
        if self.cmd_stack.undo(self.job):
            self._mark_dirty(True)
            self._refresh_all()
            self.statusBar().showMessage("Undone.", 3000)
        else:
            self.statusBar().showMessage("Nothing to undo.", 2000)

    def _on_redo(self) -> None:
        if self.cmd_stack.redo(self.job):
            self._mark_dirty(True)
            self._refresh_all()
            self.statusBar().showMessage("Redone.", 3000)
        else:
            self.statusBar().showMessage("Nothing to redo.", 2000)

    def _on_instance_dragged(self, iid: str, dx: float, dy: float) -> None:
        inst = self.job.instances.get(iid)
        if not inst or inst.locked:
            return
        tf = inst.transform
        new_tf = Transform2D(tf.x + dx, tf.y + dy, tf.rotation_deg, tf.mirrored)
        self.cmd_stack.execute(self.job, TransformInstanceCommand(iid, new_tf, "Move instance"))
        self._mark_dirty(True)
        self._refresh_all()

    def _nudge_selected(self, dx: float, dy: float) -> None:
        moved = 0
        for iid in self.workspace.selected_instance_ids():
            inst = self.job.instances.get(iid)
            if inst and not inst.locked:
                tf = inst.transform
                new_tf = Transform2D(tf.x + dx, tf.y + dy, tf.rotation_deg, tf.mirrored)
                self.cmd_stack.execute(self.job, TransformInstanceCommand(iid, new_tf, "Nudge instance"))
                moved += 1
        if moved:
            self._mark_dirty(True)
            self._refresh_all()
            self.statusBar().showMessage(f"Nudged {moved} instance(s) by ({dx:+.0f}, {dy:+.0f}) mm.", 2500)

    def _rotate_selected_by(self, delta_deg: float) -> None:
        sel = self.workspace.selected_instance_ids()
        if not sel:
            self.statusBar().showMessage("Select an instance on the sheet first to rotate.", 3000)
            return
        rotated = 0
        for iid in sel:
            inst = self.job.instances.get(iid)
            if inst and not inst.locked:
                tf = inst.transform
                new_tf = Transform2D(tf.x, tf.y, (tf.rotation_deg + delta_deg) % 360.0, tf.mirrored)
                self.cmd_stack.execute(self.job, TransformInstanceCommand(iid, new_tf, f"Rotate {delta_deg:+.1f}°"))
                rotated += 1
        if rotated:
            self._mark_dirty(True)
            self._refresh_all()
            self.statusBar().showMessage(f"Rotated {rotated} instance(s) by {delta_deg:+.1f}°.", 3000)

    def _on_rotate_selected(self) -> None:
        self._rotate_selected_by(90.0)

    # --- AutoCAD-style Interactive Rotate (Select Part <-> Pick Center <-> Visual / Degree Input) ---

    def eventFilter(self, obj, event) -> bool:
        if obj is getattr(self, "rotate_angle_spin", None) and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._on_rotate_bar_apply()
                return True
            if key == Qt.Key.Key_Escape:
                self.workspace.cancel_rotate_mode()
                return True
        return super().eventFilter(obj, event)

    def _start_interactive_rotate(self) -> None:
        """Start AutoCAD-style interactive Rotate mode (always activates even if already toggled)."""
        if self._all_sheets_overview:
            self._select_sheet_index(self.current_sheet_index)
        if not self.job.instances_on_sheet(self._current_sheet().id):
            self._sync_rotate_action_checked(False)
            QMessageBox.information(
                self,
                "Rotate",
                "There are no nested parts on the current sheet to rotate.\n"
                "Import DXF parts (Ctrl+I) and run Auto Nest (F5) first.",
            )
            return
        if self.act_measure.isChecked():
            self.act_measure.setChecked(False)
        self._sync_rotate_action_checked(True)
        self.workspace.start_rotate_mode()

    def _on_interactive_rotate_toggled(self, checked: bool) -> None:
        if checked:
            self._start_interactive_rotate()
        else:
            if self.workspace.is_rotating:
                self.workspace.cancel_rotate_mode()

    def _sync_rotate_action_checked(self, checked: bool) -> None:
        self.act_interactive_rotate.blockSignals(True)
        self.act_interactive_rotate.setChecked(checked)
        self.act_interactive_rotate.blockSignals(False)

    def _on_rotate_status_changed(self, stage: str, message: str) -> None:
        if not stage:
            self.rotate_bar.setVisible(False)
            self._sync_rotate_action_checked(False)
            return

        self.rotate_bar.setVisible(True)
        self.rotate_prompt_lbl.setText(message)
        self.statusBar().showMessage(message, 0)

        is_pick_base = stage == "pick_base"
        is_pick_angle = stage == "pick_angle"
        self.btn_rotate_use_center.setVisible(is_pick_base)
        self.rotate_angle_lbl.setVisible(is_pick_angle)
        self.rotate_angle_spin.setVisible(is_pick_angle)
        self.btn_rotate_apply.setVisible(is_pick_angle)

        if is_pick_angle:
            self.rotate_angle_spin.blockSignals(True)
            self.rotate_angle_spin.setValue(0.0)
            self.rotate_angle_spin.blockSignals(False)
            self.rotate_angle_spin.setFocus()
            self.rotate_angle_spin.selectAll()

    def _on_rotate_angle_preview_changed(self, angle_deg: float) -> None:
        self.rotate_angle_spin.blockSignals(True)
        self.rotate_angle_spin.setValue(round(angle_deg, 1))
        self.rotate_angle_spin.blockSignals(False)
        if self.rotate_angle_spin.hasFocus():
            self.rotate_angle_spin.selectAll()

    def _on_rotate_angle_spin_changed(self, value: float) -> None:
        if self.workspace.rotate_stage == "pick_angle":
            self.workspace.preview_rotate_angle(value)

    def _on_rotate_use_part_center(self) -> None:
        self.workspace.set_rotate_pivot_to_selection_center()

    def _on_rotate_bar_apply(self) -> None:
        if self.workspace.rotate_stage == "pick_angle":
            self.rotate_angle_spin.interpretText()
            self.workspace.commit_rotate_angle(self.rotate_angle_spin.value())

    def _on_interactive_rotate_committed(
        self,
        instance_ids: list,
        pivot_x: float,
        pivot_y: float,
        delta_deg: float,
    ) -> None:
        targets = [
            iid
            for iid in instance_ids
            if iid in self.job.instances and not self.job.instances[iid].locked
        ]
        if not targets:
            self._refresh_all()
            return

        if abs(delta_deg) < 1e-6:
            self._refresh_all()
            self.workspace.select_instances(targets, emit_signal=False)
            self.statusBar().showMessage("Rotate applied: 0.0° (no change).", 3000)
            return

        if len(targets) == 1:
            iid = targets[0]
            inst = self.job.instances[iid]
            new_tf = rotate_transform_about_point(inst.transform, pivot_x, pivot_y, delta_deg)
            self.cmd_stack.execute(
                self.job,
                TransformInstanceCommand(
                    iid,
                    new_tf,
                    f"Rotate {delta_deg:+.1f}° around ({pivot_x:.1f}, {pivot_y:.1f})",
                ),
            )
        else:
            before = self.job.to_dict()
            for iid in targets:
                inst = self.job.instances[iid]
                new_tf = rotate_transform_about_point(inst.transform, pivot_x, pivot_y, delta_deg)
                apply_instance_transform(self.job, iid, new_tf)
            after = self.job.to_dict()
            self.cmd_stack.push_executed(
                JobSnapshotCommand(
                    before,
                    after,
                    f"Rotate {len(targets)} parts {delta_deg:+.1f}° around ({pivot_x:.1f}, {pivot_y:.1f})",
                )
            )

        self._mark_dirty(True)
        self._refresh_all()
        self.workspace.select_instances(targets, emit_signal=False)
        if len(targets) == 1:
            self._update_selected_panel(targets[0])
        else:
            self._update_multi_selected_panel(targets)
        self.statusBar().showMessage(
            f"Rotated {len(targets)} instance(s) by {delta_deg:+.1f}° around "
            f"({pivot_x:.1f}, {pivot_y:.1f}) mm. Press Ctrl+Z to undo.",
            5000,
        )

    def _on_interactive_rotate_cancelled(self) -> None:
        self.rotate_bar.setVisible(False)
        self._sync_rotate_action_checked(False)
        self.statusBar().showMessage("Rotate cancelled.", 3000)

    def _on_rotate_custom(self) -> None:
        sel = self.workspace.selected_instance_ids()
        if not sel:
            QMessageBox.information(self, "Rotate Custom Angle", "Select one or more instances on the sheet first.")
            return
        ang, ok = QInputDialog.getDouble(
            self,
            "Rotate Selected Instance(s)",
            "Angle increment in degrees (counter-clockwise):",
            45.0,
            -360.0,
            360.0,
            1,
        )
        if ok:
            self._rotate_selected_by(ang)

    def _on_toggle_lock_selected(self) -> None:
        sel = self.workspace.selected_instance_ids()
        if not sel:
            self.statusBar().showMessage("Select an instance first to lock/unlock.", 3000)
            return
        for iid in sel:
            inst = self.job.instances.get(iid)
            if inst:
                self.cmd_stack.execute(self.job, LockInstanceCommand(iid, not inst.locked))
        self._mark_dirty(True)
        self._refresh_all()
        self.statusBar().showMessage(f"Toggled lock on {len(sel)} instance(s).", 3000)

    def _on_delete_selected_instances(self) -> None:
        sel = self.workspace.selected_instance_ids()
        if not sel:
            return
        ans = QMessageBox.question(
            self,
            "Delete Selected Instance(s)",
            f"Delete {len(sel)} selected instance(s) from the job?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        before = self.job.to_dict()
        for iid in sel:
            delete_instance(self.job, iid)
        after = self.job.to_dict()
        self.cmd_stack.execute(self.job, JobSnapshotCommand(before, after, "Delete instances"))
        self._selected_iid = None
        self._mark_dirty(True)
        self._refresh_all()
        self.statusBar().showMessage(f"Deleted {len(sel)} instance(s). Press Ctrl+Z to undo.", 4000)

    def _on_edit_instance_dialog(self, iid: str) -> None:
        inst = self.job.instances.get(iid)
        if not inst:
            return
        layer = self.job.layers.get(inst.layer_id)
        part = self.job.parts.get(inst.source_part_id)
        dlg = InstanceTransformDialog(
            inst,
            layer.name if layer else "-",
            part.name if part else "Part",
            self,
        )
        if dlg.exec() == InstanceTransformDialog.DialogCode.Accepted:
            new_tf = Transform2D(
                dlg.x_spin.value(),
                dlg.y_spin.value(),
                dlg.rot_spin.value() % 360.0,
                inst.transform.mirrored,
            )
            if new_tf != inst.transform:
                self.cmd_stack.execute(self.job, TransformInstanceCommand(iid, new_tf, "Edit transform"))
            if dlg.chk_locked.isChecked() != inst.locked:
                self.cmd_stack.execute(self.job, LockInstanceCommand(iid, dlg.chk_locked.isChecked()))
            self._mark_dirty(True)
            self._refresh_all()

    def _on_apply_selected_transform(self) -> None:
        if not self._selected_iid or self._selected_iid not in self.job.instances:
            return
        inst = self.job.instances[self._selected_iid]
        if inst.locked:
            QMessageBox.warning(self, "Instance Locked", "Unlock this instance (L) before changing its transform.")
            return
        new_tf = Transform2D(
            self.sel_x_spin.value(),
            self.sel_y_spin.value(),
            self.sel_rot_spin.value() % 360.0,
            inst.transform.mirrored,
        )
        self.cmd_stack.execute(self.job, TransformInstanceCommand(inst.id, new_tf, "Edit transform"))
        self._mark_dirty(True)
        self._refresh_all()
        self.statusBar().showMessage("Updated instance transform.", 3000)

    def _update_selected_panel(self, iid: str) -> None:
        inst = self.job.instances.get(iid)
        if not inst:
            self._on_selection_cleared()
            return
        self._selected_iid = iid
        layer = self.job.layers.get(inst.layer_id)
        part = self.job.parts.get(inst.source_part_id)
        flagged = sum(1 for c in (inst.kerf_contours or inst.contours) if c.flagged_no_lead)
        self.prop_lbl.setText(
            f"<b>Layer:</b> {layer.name if layer else '-'}<br>"
            f"<b>Part:</b> {part.name if part else '-'} (#{inst.instance_number})<br>"
            f"<b>Locked:</b> {'Yes' if inst.locked else 'No'} &nbsp;|&nbsp; "
            f"<b>Leads:</b> {len(inst.leads)} &nbsp;|&nbsp; <b>No-Lead Flags:</b> {flagged}"
        )
        self.sel_x_spin.blockSignals(True)
        self.sel_y_spin.blockSignals(True)
        self.sel_rot_spin.blockSignals(True)
        self.sel_x_spin.setValue(inst.transform.x)
        self.sel_y_spin.setValue(inst.transform.y)
        self.sel_rot_spin.setValue(inst.transform.rotation_deg)
        self.sel_x_spin.blockSignals(False)
        self.sel_y_spin.blockSignals(False)
        self.sel_rot_spin.blockSignals(False)

        self.sel_transform_box.setEnabled(not inst.locked)
        self.btn_sel_rot_ccw.setEnabled(not inst.locked)
        self.btn_sel_rot_cw.setEnabled(not inst.locked)
        self.btn_sel_rot_interactive.setEnabled(not inst.locked)
        self.btn_sel_lock.setEnabled(True)
        self.btn_sel_lock.setText("Unlock" if inst.locked else "Lock")
        self.btn_regen_sel.setEnabled(True)
        self.btn_del_sel.setEnabled(True)

    def _update_multi_selected_panel(self, iids: list[str]) -> None:
        self._selected_iid = iids[0] if iids else None
        insts = [self.job.instances[i] for i in iids if i in self.job.instances]
        if not insts:
            self._on_selection_cleared()
            return
        part_names = sorted({
            self.job.parts[i.source_part_id].name
            for i in insts
            if i.source_part_id in self.job.parts
        })
        names_str = ", ".join(part_names[:3]) + (f" (+{len(part_names) - 3} more)" if len(part_names) > 3 else "")
        self.prop_lbl.setText(
            f"<b>{len(insts)} instance(s) selected</b><br>"
            f"<b>Part(s):</b> {names_str}<br>"
            f"Use Rotate, Lock, Regenerate Plasma, or Arrow keys to nudge all selected."
        )
        self.sel_transform_box.setEnabled(False)
        self.btn_sel_rot_ccw.setEnabled(True)
        self.btn_sel_rot_cw.setEnabled(True)
        self.btn_sel_rot_interactive.setEnabled(True)
        self.btn_sel_lock.setEnabled(True)
        self.btn_sel_lock.setText("Lock / Unlock")
        self.btn_regen_sel.setEnabled(True)
        self.btn_del_sel.setEnabled(True)

    def _on_instance_selected(self, iid: str) -> None:
        self._update_selected_panel(iid)
        if self._syncing_selection:
            return
        inst = self.job.instances.get(iid)
        if inst:
            self._select_parts_in_table([inst.source_part_id])
            self.layer_panel.select_instance_row(iid)

    def _on_instances_selected(self, iids: list[str]) -> None:
        if not iids:
            self._on_selection_cleared()
            return
        if len(iids) == 1:
            self._on_instance_selected(iids[0])
            return
        self._update_multi_selected_panel(iids)
        if self._syncing_selection:
            return
        pids = [
            self.job.instances[i].source_part_id
            for i in iids
            if i in self.job.instances
        ]
        self._select_parts_in_table(pids)

    def _on_selection_cleared(self) -> None:
        self._selected_iid = None
        if not self._syncing_selection and hasattr(self, "parts_table"):
            self._syncing_selection = True
            self.parts_table.blockSignals(True)
            try:
                self.parts_table.clearSelection()
            finally:
                self.parts_table.blockSignals(False)
                self._syncing_selection = False
        self.prop_lbl.setText(
            "No instance selected.\n\nClick any part on the sheet or in the Parts list to inspect or edit it, "
            "or double-click a part to edit exact coordinates."
        )
        self.sel_transform_box.setEnabled(False)
        self.btn_sel_rot_ccw.setEnabled(False)
        self.btn_sel_rot_cw.setEnabled(False)
        self.btn_sel_rot_interactive.setEnabled(False)
        self.btn_sel_lock.setEnabled(False)
        self.btn_regen_sel.setEnabled(False)
        self.btn_del_sel.setEnabled(False)

    def _on_regen_selected(self) -> None:
        sel = self.workspace.selected_instance_ids()
        if not sel:
            return
        for iid in sel:
            prepare_instance_plasma(self.job, iid)
        self._mark_dirty(True)
        self._refresh_all()
        self.statusBar().showMessage(f"Regenerated plasma leads/kerf for {len(sel)} instance(s).", 4000)

    def _on_state_changed(self) -> None:
        raw = self.state_combo.currentData()
        if raw is not None:
            state = raw if isinstance(raw, GeometryState) else GeometryState(str(raw))
            self.workspace.set_geometry_state(state)
            self._refresh_workspace_and_status()

    def _select_sheet_index(self, idx: int) -> None:
        if not self.job.sheets:
            return
        if idx == len(self.job.sheets) and len(self.job.sheets) > 1:
            self._all_sheets_overview = True
        else:
            self._all_sheets_overview = False
            self.current_sheet_index = max(0, min(idx, len(self.job.sheets) - 1))
        self._on_sim_stop()
        self._refresh_sheet_combo()
        self._refresh_workspace_and_status()
        self.workspace.fit_sheet()

    def _on_sheet_changed(self, idx: int) -> None:
        if idx >= 0:
            self._select_sheet_index(idx)

    def _on_sheet_tab_changed(self, idx: int) -> None:
        if idx >= 0:
            self._select_sheet_index(idx)

    def _on_preview_all_sheets(self) -> None:
        dlg = AllSheetsPreviewDialog(self.job, self.workspace.geometry_state, self)
        if dlg.exec() == AllSheetsPreviewDialog.DialogCode.Accepted and dlg.selected_sheet_index is not None:
            self._select_sheet_index(dlg.selected_sheet_index)

    def _switch_sheet_delta(self, delta: int) -> None:
        if not self.job.sheets:
            return
        if self._all_sheets_overview:
            self._select_sheet_index(0 if delta > 0 else len(self.job.sheets) - 1)
            return
        nxt = max(0, min(len(self.job.sheets) - 1, self.current_sheet_index + delta))
        if nxt != self.current_sheet_index:
            self._select_sheet_index(nxt)

    def _on_cursor_moved(self, x: float, y: float) -> None:
        self.lbl_coords.setText(f"X: {x:.2f}  Y: {y:.2f} mm")

    # --- Help Dialogs ---

    def _on_show_shortcuts(self) -> None:
        dlg = ShortcutsDialog(self)
        dlg.exec()

    def _on_about(self) -> None:
        QMessageBox.about(
            self,
            "About PlasmaNest",
            "<h3>PlasmaNest</h3>"
            "<p>Offline DXF Nesting &amp; Plasma Cutting Preparation Tool.</p>"
            "<p>Exports AutoCAD-compatible R2010 DXFs with per-instance layers, kerf compensation, "
            "lead-in/out polylines, CSV reports, and PDF Job Cards.</p>"
            "<p>Press <b>F1</b> anytime for the full Keyboard Shortcuts &amp; Quick Guide.</p>",
        )

    # --- Simulation controls ---

    def _ensure_sim_player(self) -> SimulationPlayer:
        if self._sim_player is None:
            segs = build_sheet_simulation(self.job, self._current_sheet().id)
            self._sim_player = SimulationPlayer(segs)
        return self._sim_player

    def _on_sim_play(self) -> None:
        p = self._ensure_sim_player()
        if not p.segments:
            QMessageBox.information(
                self,
                "Cut Simulation",
                "No cut paths found on this sheet.\n\nRun Auto Nest (F5) and Plasma Prep (F6) first.",
            )
            return
        p.play()
        interval = max(10, int(60 / max(0.25, self.sim_speed.value())))
        self._sim_timer.start(interval)

    def _on_sim_pause(self) -> None:
        self._sim_timer.stop()
        if self._sim_player:
            self._sim_player.pause()
        self.sim_status_lbl.setText("Paused")

    def _on_sim_stop(self) -> None:
        self._sim_timer.stop()
        self._sim_player = None
        self.workspace.clear_simulation_overlay()
        self.sim_status_lbl.setText("Stopped")

    def _on_sim_tick(self) -> None:
        self._on_sim_step_fwd()
        if self._sim_player and self._sim_player.done:
            self._sim_timer.stop()
            self.sim_status_lbl.setText("Simulation complete")

    def _on_sim_step_fwd(self) -> None:
        p = self._ensure_sim_player()
        seg = p.step_forward()
        if seg:
            self.workspace.draw_simulation_segment(seg.start, seg.end, seg.is_rapid)
            self.sim_status_lbl.setText(f"Op #{seg.sequence_number} ({seg.role}) [{p.index}/{len(p.segments)}]")

    def _on_sim_step_back(self) -> None:
        p = self._ensure_sim_player()
        p.step_back()
        self.workspace.clear_simulation_overlay()
        for seg in p.segments[: p.index]:
            self.workspace.draw_simulation_segment(seg.start, seg.end, seg.is_rapid)
        self.sim_status_lbl.setText(f"Step {p.index}/{len(p.segments)}")
