"""QGraphicsView vector workspace with zoom, pan, fit, grid, measure, hover/selection, context menu, and simulation."""

from __future__ import annotations

import math
from typing import Dict, List, Optional

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPen, QWheelEvent
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsLineItem,
    QGraphicsPathItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
)

from app.ui.theme import make_barlow_font
from core.geometry import Point2D, Primitive
from core.models import GeometryState, Job, Sheet


def primitives_to_qpath(primitives: List[Primitive], chord_tol: float = 0.2) -> QPainterPath:
    """Convert exact primitives into a QPainterPath (Y flipped for CAD +Y up -> Qt +Y down)."""
    path = QPainterPath()
    for prim in primitives:
        pts = prim.sample_points(chord_tol=chord_tol)
        if len(pts) < 2:
            continue
        path.moveTo(pts[0].x, -pts[0].y)
        for p in pts[1:]:
            path.lineTo(p.x, -p.y)
    return path


class InstanceGraphicsItem(QGraphicsPathItem):
    """Selectable/movable vector item representing one PartInstance (profile + leads) with hover & selection highlight."""

    def __init__(
        self,
        instance_id: str,
        path: QPainterPath,
        color: QColor,
        locked: bool = False,
        tooltip: str = "",
    ):
        super().__init__(path)
        self.instance_id = instance_id
        self.locked = locked
        self._color = color
        self._hovered = False
        self._base_pen = QPen(color, 1.5, Qt.PenStyle.SolidLine)
        self._base_pen.setCosmetic(True)
        self._hover_pen = QPen(color.lighter(145), 2.3, Qt.PenStyle.SolidLine)
        self._hover_pen.setCosmetic(True)
        self._selected_pen = QPen(QColor(255, 255, 110), 2.5, Qt.PenStyle.SolidLine)
        self._selected_pen.setCosmetic(True)

        self.setPen(self._base_pen)
        self.setAcceptHoverEvents(True)
        if tooltip:
            self.setToolTip(tooltip)
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | (QGraphicsItem.GraphicsItemFlag.ItemIsMovable if not locked else QGraphicsItem.GraphicsItemFlag(0))
        )
        self.setZValue(10)

    def _update_visual_pen(self) -> None:
        if self.isSelected():
            self.setPen(self._selected_pen)
            self.setZValue(15)
        elif self._hovered:
            self.setPen(self._hover_pen)
            self.setZValue(12)
        else:
            self.setPen(self._base_pen)
            self.setZValue(10)

    def hoverEnterEvent(self, event) -> None:
        self._hovered = True
        self._update_visual_pen()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event) -> None:
        self._hovered = False
        self._update_visual_pen()
        super().hoverLeaveEvent(event)

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged:
            self._update_visual_pen()
        return super().itemChange(change, value)


class VectorWorkspace(QGraphicsView):
    """Interactive 2D CAD vector workspace."""

    instanceSelected = Signal(str)
    instancesSelected = Signal(list)
    selectionCleared = Signal()
    instanceDoubleClicked = Signal(str)
    instanceMoved = Signal(str, float, float)  # instance_id, dx_mm, dy_mm (CAD coords)
    cursorMoved = Signal(float, float)  # x_mm, y_mm
    measureUpdated = Signal(str)
    contextMenuRequested = Signal(QPoint, object)  # global_pos, Optional[instance_id]
    sheetOverviewActivated = Signal(int)  # 0-based sheet index double-clicked in All Sheets overview
    rotateStatusChanged = Signal(str, str)  # stage ("", "select_part", "pick_base", "pick_angle"), prompt text
    rotateAnglePreviewChanged = Signal(float)  # live angle in degrees while dragging/moving mouse
    rotateCommitted = Signal(list, float, float, float)  # instance_ids, pivot_x, pivot_y, delta_deg
    rotateCancelled = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setBackgroundBrush(QBrush(QColor(18, 22, 28)))
        self.setMouseTracking(True)

        self._panning = False
        self._pan_start = QPointF()
        self._grid_enabled = True
        self._grid_spacing = 50.0
        self._snap_enabled = False
        self._measure_mode = False
        self._measure_start: Optional[Point2D] = None
        self._measure_line_item: Optional[QGraphicsLineItem] = None
        self._measure_label_item: Optional[QGraphicsSimpleTextItem] = None
        self._geometry_state = GeometryState.NESTING
        self._instance_items: Dict[str, InstanceGraphicsItem] = {}
        self._drag_start_positions: Dict[str, QPointF] = {}
        self._sim_overlay_items: List[QGraphicsItem] = []
        self._overview_mode = False
        self._sheet_overview_rects: List[tuple[int, QRectF]] = []

        # AutoCAD-style interactive Rotate state
        self._rotate_stage: Optional[str] = None  # None | "select_part" | "pick_base" | "pick_angle"
        self._rotate_target_ids: List[str] = []
        self._rotate_pivot: Optional[Point2D] = None
        self._rotate_current_angle: float = 0.0
        self._rotate_overlay_items: List[QGraphicsItem] = []
        self._rotate_last_mouse_vp: Optional[QPoint] = None

    @property
    def geometry_state(self) -> GeometryState:
        return self._geometry_state

    def set_geometry_state(self, state: GeometryState) -> None:
        self._geometry_state = state

    def set_grid_enabled(self, enabled: bool) -> None:
        self._grid_enabled = enabled
        self.viewport().update()

    def set_snap_enabled(self, enabled: bool) -> None:
        self._snap_enabled = enabled

    def set_measure_mode(self, enabled: bool) -> None:
        if enabled and self._rotate_stage is not None:
            self.cancel_rotate_mode()
        self._measure_mode = enabled
        self._measure_start = None
        self._clear_measure_overlay()
        if enabled:
            self.setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    # --- AutoCAD-style Interactive Rotate ---

    @property
    def is_rotating(self) -> bool:
        return self._rotate_stage is not None

    @property
    def rotate_stage(self) -> Optional[str]:
        return self._rotate_stage

    @property
    def rotate_pivot(self) -> Optional[Point2D]:
        return self._rotate_pivot

    @property
    def rotate_target_ids(self) -> List[str]:
        return list(self._rotate_target_ids)

    def start_rotate_mode(self, selected_ids: Optional[List[str]] = None) -> bool:
        """Start AutoCAD-style Rotate (supports both Noun-Verb and Verb-Noun workflows)."""
        if self._overview_mode:
            return False
        if self._measure_mode:
            self.set_measure_mode(False)
        self._reset_rotate_visuals()

        cand = list(selected_ids) if selected_ids is not None else self.selected_instance_ids()
        unlocked = [
            iid
            for iid in cand
            if iid in self._instance_items and not self._instance_items[iid].locked
        ]

        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self._rotate_pivot = None
        self._rotate_current_angle = 0.0
        self._rotate_last_mouse_vp = None

        if unlocked:
            # Noun-Verb: part(s) already selected -> ask for center of rotation
            self._rotate_target_ids = unlocked
            self.select_instances(unlocked, emit_signal=False)
            self._rotate_stage = "pick_base"
            self.setCursor(Qt.CursorShape.CrossCursor)
            self.rotateStatusChanged.emit(
                "pick_base",
                f"ROTATE ({len(unlocked)} part{'s' if len(unlocked) != 1 else ''}): "
                "Click center of rotation point on canvas, or click 'Use Part Center'.",
            )
        else:
            # Verb-Noun: click a part first
            self._rotate_target_ids = []
            self._rotate_stage = "select_part"
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            if cand:
                msg = "ROTATE: Selected part(s) are locked — unlock first or click an unlocked part (Esc to cancel)."
            else:
                msg = "ROTATE: Click a part on the sheet to rotate (Esc to cancel)."
            self.rotateStatusChanged.emit("select_part", msg)
        return True

    def set_rotate_pivot(self, cad_pt: Point2D) -> bool:
        """Set the center of rotation point (in CAD mm) and enter angle pick/input stage."""
        if self._rotate_stage not in ("pick_base", "pick_angle") or not self._rotate_target_ids:
            return False
        self._rotate_pivot = cad_pt
        self._rotate_current_angle = 0.0
        self._rotate_stage = "pick_angle"
        self._rotate_last_mouse_vp = None
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._apply_rotate_preview(0.0, cursor_cad=None)
        self.rotateAnglePreviewChanged.emit(0.0)
        self.rotateStatusChanged.emit(
            "pick_angle",
            f"ROTATE around ({cad_pt.x:.1f}, {cad_pt.y:.1f}) mm: Move mouse & click (Shift = 15° snap), "
            "or type angle in degrees & press Enter.",
        )
        return True

    def set_rotate_pivot_to_selection_center(self) -> bool:
        """Convenience: set center of rotation to the bounding-box center of target part(s)."""
        if not self._rotate_target_ids:
            return False
        union = QRectF()
        for iid in self._rotate_target_ids:
            item = self._instance_items.get(iid)
            if item is not None:
                r = item.boundingRect()
                union = union.united(r) if not union.isNull() else r
        if union.isNull():
            return False
        center = union.center()
        return self.set_rotate_pivot(Point2D(center.x(), -center.y()))

    def preview_rotate_angle(self, angle_deg: float) -> None:
        """Update live rotation preview from a typed degree value."""
        if self._rotate_stage != "pick_angle" or self._rotate_pivot is None:
            return
        self._rotate_current_angle = float(angle_deg)
        self._apply_rotate_preview(self._rotate_current_angle, cursor_cad=None)

    def commit_rotate_angle(self, angle_deg: Optional[float] = None) -> bool:
        """Commit the rotation around the chosen pivot and exit rotate mode."""
        if self._rotate_stage != "pick_angle" or self._rotate_pivot is None or not self._rotate_target_ids:
            return False
        delta = self._rotate_current_angle if angle_deg is None else float(angle_deg)
        targets = list(self._rotate_target_ids)
        pivot = self._rotate_pivot
        self._exit_rotate_mode_internal(emit_cancel=False)
        self.rotateCommitted.emit(targets, pivot.x, pivot.y, delta)
        return True

    def cancel_rotate_mode(self) -> None:
        """Cancel interactive rotate mode and restore original visual state."""
        if self._rotate_stage is None:
            return
        self._exit_rotate_mode_internal(emit_cancel=True)

    def _exit_rotate_mode_internal(self, emit_cancel: bool) -> None:
        self._reset_rotate_visuals()
        self._rotate_stage = None
        self._rotate_target_ids = []
        self._rotate_pivot = None
        self._rotate_current_angle = 0.0
        self._rotate_last_mouse_vp = None
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
        self.setCursor(Qt.CursorShape.CrossCursor if self._measure_mode else Qt.CursorShape.ArrowCursor)
        self.rotateStatusChanged.emit("", "")
        if emit_cancel:
            self.rotateCancelled.emit()

    def _clear_rotate_overlay(self) -> None:
        for item in self._rotate_overlay_items:
            if item.scene() is self._scene:
                self._scene.removeItem(item)
        self._rotate_overlay_items.clear()

    def _reset_rotate_visuals(self) -> None:
        for iid in self._rotate_target_ids:
            item = self._instance_items.get(iid)
            if item is not None and item.scene() is self._scene:
                item.setRotation(0.0)
                item.setTransformOriginPoint(0.0, 0.0)
        self._clear_rotate_overlay()

    def _apply_rotate_preview(self, angle_deg: float, cursor_cad: Optional[Point2D]) -> None:
        if self._rotate_pivot is None:
            return
        cx, cy = self._rotate_pivot.x, self._rotate_pivot.y
        for iid in self._rotate_target_ids:
            item = self._instance_items.get(iid)
            if item is not None:
                item.setTransformOriginPoint(cx, -cy)
                item.setRotation(-angle_deg)

        self._clear_rotate_overlay()

        # Pivot crosshair + center ring (constant screen pixel size)
        cross = QPainterPath()
        cross.moveTo(-10.0, 0.0)
        cross.lineTo(10.0, 0.0)
        cross.moveTo(0.0, -10.0)
        cross.lineTo(0.0, 10.0)
        cross.addEllipse(QPointF(0.0, 0.0), 5.0, 5.0)
        pivot_pen = QPen(QColor(56, 189, 248), 2.0)
        pivot_pen.setCosmetic(True)
        pivot_item = self._scene.addPath(cross, pivot_pen)
        pivot_item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        pivot_item.setPos(cx, -cy)
        pivot_item.setZValue(50)
        self._rotate_overlay_items.append(pivot_item)

        # Reference 0° horizontal ray and current angle arm
        if cursor_cad is not None:
            arm_len = max(25.0, self._rotate_pivot.distance_to(cursor_cad))
        else:
            union = QRectF()
            for iid in self._rotate_target_ids:
                it = self._instance_items.get(iid)
                if it is not None:
                    r = it.boundingRect()
                    union = union.united(r) if not union.isNull() else r
            arm_len = max(40.0, max(union.width(), union.height()) * 0.65) if not union.isNull() else 80.0

        ref_pen = QPen(QColor(148, 163, 184, 170), 1.2, Qt.PenStyle.DashLine)
        ref_pen.setCosmetic(True)
        ref_line = self._scene.addLine(cx, -cy, cx + arm_len, -cy, ref_pen)
        ref_line.setZValue(48)
        self._rotate_overlay_items.append(ref_line)

        rad = math.radians(angle_deg)
        end_x = cx + arm_len * math.cos(rad)
        end_y = cy + arm_len * math.sin(rad)
        arm_pen = QPen(QColor(56, 189, 248), 1.8, Qt.PenStyle.SolidLine)
        arm_pen.setCosmetic(True)
        arm_line = self._scene.addLine(cx, -cy, end_x, -end_y, arm_pen)
        arm_line.setZValue(49)
        self._rotate_overlay_items.append(arm_line)

        lbl = self._scene.addSimpleText(f" {angle_deg:+.1f}° ", make_barlow_font(9.5, bold=True))
        lbl.setBrush(QBrush(QColor(250, 204, 21)))
        lbl.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        lbl.setPos(end_x, -end_y)
        lbl.setZValue(51)
        self._rotate_overlay_items.append(lbl)

    def _clear_measure_overlay(self) -> None:
        for attr in ("_measure_line_item", "_measure_label_item"):
            item = getattr(self, attr)
            if item is not None and item.scene() is self._scene:
                self._scene.removeItem(item)
            setattr(self, attr, None)

    def _update_measure_overlay(self, p1: Point2D, p2: Point2D) -> None:
        self._clear_measure_overlay()
        pen = QPen(QColor(56, 189, 248), 1.8, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        self._measure_line_item = self._scene.addLine(p1.x, -p1.y, p2.x, -p2.y, pen)
        self._measure_line_item.setZValue(40)

        dist = p1.distance_to(p2)
        lbl = self._scene.addSimpleText(f" {dist:.2f} mm ", make_barlow_font(9.5, bold=True))
        lbl.setBrush(QBrush(QColor(250, 204, 21)))
        lbl.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        lbl.setPos((p1.x + p2.x) * 0.5, -(p1.y + p2.y) * 0.5)
        lbl.setZValue(41)
        self._measure_label_item = lbl

    def render_job_sheet(self, job: Job, sheet: Sheet, show_rapids: bool = False) -> None:
        if self._rotate_stage is not None:
            self._exit_rotate_mode_internal(emit_cancel=True)
        self._overview_mode = False
        self._sheet_overview_rects.clear()
        prev_selected = set(self.selected_instance_ids())
        self._scene.clear()
        self._instance_items.clear()
        self._sim_overlay_items.clear()
        self._rotate_overlay_items.clear()
        self._measure_line_item = None
        self._measure_label_item = None

        # Draw sheet boundary (_SHEET) in CAD coords (0..width, 0..height -> Qt y: -height..0)
        sheet_rect = QRectF(0.0, -sheet.height, sheet.width, sheet.height)
        sheet_pen = QPen(QColor(180, 195, 215), 1.6)
        sheet_pen.setCosmetic(True)
        sheet_item = self._scene.addRect(sheet_rect, sheet_pen, QBrush(QColor(24, 29, 38)))
        sheet_item.setZValue(0)

        # Subtle origin axes (0,0) and sheet dimension labels
        axis_len = max(30.0, min(sheet.width, sheet.height) * 0.06)
        x_pen = QPen(QColor(239, 68, 68, 190), 1.6)
        x_pen.setCosmetic(True)
        y_pen = QPen(QColor(34, 197, 94, 190), 1.6)
        y_pen.setCosmetic(True)
        self._scene.addLine(0.0, 0.0, axis_len, 0.0, x_pen).setZValue(3)
        self._scene.addLine(0.0, 0.0, 0.0, -axis_len, y_pen).setZValue(3)

        w_lbl = self._scene.addSimpleText(f" {sheet.width:.0f} mm ", make_barlow_font(9.0))
        w_lbl.setBrush(QBrush(QColor(148, 163, 184)))
        w_lbl.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        w_lbl.setPos(sheet.width * 0.5, 10.0)
        w_lbl.setZValue(3)

        h_lbl = self._scene.addSimpleText(f" {sheet.height:.0f} mm ", make_barlow_font(9.0))
        h_lbl.setBrush(QBrush(QColor(148, 163, 184)))
        h_lbl.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        h_lbl.setPos(-10.0, -sheet.height * 0.5)
        h_lbl.setZValue(3)

        # Draw remnant outline if applicable
        if sheet.is_remnant and len(sheet.remnant_polygon) >= 3:
            rpath = QPainterPath()
            p0 = sheet.remnant_polygon[0]
            rpath.moveTo(p0[0], -p0[1])
            for px, py in sheet.remnant_polygon[1:]:
                rpath.lineTo(px, -py)
            rpath.closeSubpath()
            rpen = QPen(QColor(120, 210, 140), 1.5, Qt.PenStyle.DashLine)
            rpen.setCosmetic(True)
            self._scene.addPath(rpath, rpen).setZValue(1)

        # Draw margin (_MARGIN)
        m = sheet.edge_margin
        if sheet.width > 2 * m and sheet.height > 2 * m:
            m_rect = QRectF(m, -(sheet.height - m), sheet.width - 2 * m, sheet.height - 2 * m)
            m_pen = QPen(QColor(82, 104, 130), 1.0, Qt.PenStyle.DashLine)
            m_pen.setCosmetic(True)
            self._scene.addRect(m_rect, m_pen).setZValue(1)

        # Draw keepout & defect zones
        for z in sheet.keepout_zones:
            self._draw_zone(z, QColor(230, 140, 40, 160), QColor(230, 140, 40, 40))
        for z in sheet.defect_zones:
            self._draw_zone(z, QColor(230, 60, 60, 180), QColor(230, 60, 60, 50))

        # Draw instances on this sheet
        sheet_insts = job.instances_on_sheet(sheet.id)
        if not sheet_insts and not job.parts:
            hint = self._scene.addSimpleText(
                "Drop .dxf files here or press Ctrl+I to import parts",
                make_barlow_font(10.0),
            )
            hint.setBrush(QBrush(QColor(100, 116, 139)))
            hint.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
            hint.setPos(sheet.width * 0.34, -sheet.height * 0.52)
            hint.setZValue(4)

        for inst in sheet_insts:
            layer = job.layers.get(inst.layer_id)
            if layer and not layer.visible:
                continue
            part = job.parts.get(inst.source_part_id)
            rgb = layer.color_rgb if layer else (0, 200, 255)
            color = QColor(*rgb)
            locked = inst.locked or (layer.locked if layer else False)

            if self._geometry_state == GeometryState.CUTTING and inst.kerf_contours:
                contours_to_draw = inst.kerf_contours
            else:
                contours_to_draw = inst.contours

            combined = QPainterPath()
            for c in contours_to_draw:
                combined.addPath(primitives_to_qpath(c.primitives))

            tip = (
                f"{part.name if part else 'Part'} (#{inst.instance_number})\n"
                f"Layer: {layer.name if layer else '-'}\n"
                f"Pos: ({inst.transform.x:.1f}, {inst.transform.y:.1f}) mm | Rot: {inst.transform.rotation_deg:.1f}°\n"
                f"Locked: {'Yes' if locked else 'No'} | Leads: {len(inst.leads)} | Microjoints: {len(inst.microjoints)}\n"
                "Double-click to edit • Right-click for actions"
            )
            item = InstanceGraphicsItem(inst.id, combined, color, locked=locked, tooltip=tip)
            self._scene.addItem(item)
            self._instance_items[inst.id] = item
            if inst.id in prev_selected:
                item.setSelected(True)

            # Draw leads in CUTTING state
            if self._geometry_state == GeometryState.CUTTING and inst.leads:
                lead_path = QPainterPath()
                for lead in inst.leads:
                    lead_path.addPath(primitives_to_qpath(lead.primitives))
                lpen = QPen(color.lighter(135), 1.2, Qt.PenStyle.DashDotLine)
                lpen.setCosmetic(True)
                litem = QGraphicsPathItem(lead_path, item)
                litem.setPen(lpen)

            # Highlight active microjoint gaps in CUTTING state so ON/OFF is immediately visible
            if self._geometry_state == GeometryState.CUTTING and inst.microjoints:
                mj_pen = QPen(QColor(251, 146, 60), 2.2)
                mj_pen.setCosmetic(True)
                mj_brush = QBrush(QColor(251, 146, 60, 140))
                for c in contours_to_draw:
                    if len(c.primitives) >= 2:
                        for idx_p in range(len(c.primitives) - 1):
                            ep = c.primitives[idx_p].end_point()
                            sp_next = c.primitives[idx_p + 1].start_point()
                            gap = ep.distance_to(sp_next)
                            if 0.2 <= gap <= 30.0:
                                mx = (ep.x + sp_next.x) * 0.5
                                my = (ep.y + sp_next.y) * 0.5
                                self._scene.addEllipse(mx - 2.5, -my - 2.5, 5.0, 5.0, mj_pen, mj_brush).setZValue(22)

            # Flag closed contours with no lead
            for c in contours_to_draw:
                if c.closed and c.flagged_no_lead and c.primitives:
                    bx0, by0, bx1, by1 = c.bbox()
                    cx, cy = (bx0 + bx1) * 0.5, (by0 + by1) * 0.5
                    flag_pen = QPen(QColor(255, 70, 70), 2.0)
                    flag_pen.setCosmetic(True)
                    self._scene.addEllipse(cx - 2.0, -cy - 2.0, 4.0, 4.0, flag_pen).setZValue(20)

        self._scene.setSceneRect(sheet_rect.adjusted(-100, -100, 100, 100))

    def render_all_sheets(self, job: Job) -> None:
        """Render ALL sheets in `job.sheets` together in a zoomable multi-sheet overview grid."""
        if self._rotate_stage is not None:
            self._exit_rotate_mode_internal(emit_cancel=True)
        self._overview_mode = True
        self._sheet_overview_rects.clear()
        self._scene.clear()
        self._instance_items.clear()
        self._sim_overlay_items.clear()
        self._rotate_overlay_items.clear()
        self._measure_line_item = None
        self._measure_label_item = None

        sheets = job.sheets
        if not sheets:
            return

        cols = 1 if len(sheets) == 1 else (2 if len(sheets) <= 4 else 3)
        max_w = max(s.width for s in sheets)
        max_h = max(s.height for s in sheets)
        pad_x = max(160.0, max_w * 0.10)
        pad_y = max(220.0, max_h * 0.16)
        cell_w = max_w + pad_x
        cell_h = max_h + pad_y

        for idx, sheet in enumerate(sheets):
            col = idx % cols
            row = idx // cols
            ox = col * cell_w
            oy = row * cell_h  # Qt Y goes down; sheet occupies [oy, oy + sheet.height]

            # Sheet rectangle in scene coordinates: CAD (x, y) -> Qt (ox + x, oy + sheet.height - y)
            sheet_rect = QRectF(ox, oy, sheet.width, sheet.height)
            self._sheet_overview_rects.append((idx, sheet_rect))

            sheet_pen = QPen(QColor(56, 189, 248), 1.8)
            sheet_pen.setCosmetic(True)
            self._scene.addRect(sheet_rect, sheet_pen, QBrush(QColor(24, 29, 38))).setZValue(0)

            insts = job.instances_on_sheet(sheet.id)
            s_area = max(1e-6, sheet.width * sheet.height)
            p_area = sum(job.parts[i.source_part_id].net_area for i in insts if i.source_part_id in job.parts)
            util = min(100.0, p_area / s_area * 100.0)

            banner = self._scene.addSimpleText(
                f"Sheet {sheet.index}  •  {sheet.width:.0f}×{sheet.height:.0f} mm  •  "
                f"{len(insts)} part(s)  •  {util:.1f}% util  (Double-click to open)",
                make_barlow_font(9.5, bold=True),
            )
            banner.setBrush(QBrush(QColor(125, 211, 252)))
            banner.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
            banner.setPos(ox, oy - max(35.0, max_h * 0.035))
            banner.setZValue(5)

            m = sheet.edge_margin
            if sheet.width > 2 * m and sheet.height > 2 * m:
                m_rect = QRectF(ox + m, oy + m, sheet.width - 2 * m, sheet.height - 2 * m)
                m_pen = QPen(QColor(82, 104, 130), 1.0, Qt.PenStyle.DashLine)
                m_pen.setCosmetic(True)
                self._scene.addRect(m_rect, m_pen).setZValue(1)

            for inst in insts:
                layer = job.layers.get(inst.layer_id)
                if layer and not layer.visible:
                    continue
                rgb = layer.color_rgb if layer else (0, 200, 255)
                color = QColor(*rgb)
                contours_to_draw = (
                    inst.kerf_contours
                    if (self._geometry_state == GeometryState.CUTTING and inst.kerf_contours)
                    else inst.contours
                )
                combined = QPainterPath()
                for c in contours_to_draw:
                    combined.addPath(primitives_to_qpath(c.primitives))
                combined.translate(ox, oy + sheet.height)
                pen = QPen(color, 1.4)
                pen.setCosmetic(True)
                self._scene.addPath(combined, pen).setZValue(10)

                if self._geometry_state == GeometryState.CUTTING and inst.leads:
                    lead_path = QPainterPath()
                    for lead in inst.leads:
                        lead_path.addPath(primitives_to_qpath(lead.primitives))
                    lead_path.translate(ox, oy + sheet.height)
                    lpen = QPen(color.lighter(135), 1.1, Qt.PenStyle.DashDotLine)
                    lpen.setCosmetic(True)
                    self._scene.addPath(lead_path, lpen).setZValue(11)

        all_rect = self._scene.itemsBoundingRect().adjusted(-120, -140, 120, 120)
        if not all_rect.isNull():
            self._scene.setSceneRect(all_rect)

    def _draw_zone(self, zone, stroke: QColor, fill: QColor) -> None:
        pen = QPen(stroke, 1.2, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        brush = QBrush(fill)
        p = zone.params
        if zone.shape == "rect":
            x, y, w, h = p.get("x", 0), p.get("y", 0), p.get("w", 50), p.get("h", 50)
            self._scene.addRect(QRectF(x, -(y + h), w, h), pen, brush).setZValue(2)
        elif zone.shape == "circle":
            cx, cy, r = p.get("cx", 0), p.get("cy", 0), p.get("r", 25)
            self._scene.addEllipse(QRectF(cx - r, -(cy + r), 2 * r, 2 * r), pen, brush).setZValue(2)
        elif zone.shape == "polygon":
            pts = p.get("points", [])
            if len(pts) >= 3:
                path = QPainterPath()
                path.moveTo(pts[0][0], -pts[0][1])
                for px, py in pts[1:]:
                    path.lineTo(px, -py)
                path.closeSubpath()
                self._scene.addPath(path, pen, brush).setZValue(2)

    def clear_simulation_overlay(self) -> None:
        for item in self._sim_overlay_items:
            if item.scene() is self._scene:
                self._scene.removeItem(item)
        self._sim_overlay_items.clear()

    def draw_simulation_segment(self, p1: Point2D, p2: Point2D, is_rapid: bool) -> None:
        path = QPainterPath()
        path.moveTo(p1.x, -p1.y)
        path.lineTo(p2.x, -p2.y)
        if is_rapid:
            pen = QPen(QColor(255, 220, 60), 1.3, Qt.PenStyle.DotLine)
        else:
            pen = QPen(QColor(255, 80, 40), 2.2, Qt.PenStyle.SolidLine)
        pen.setCosmetic(True)
        item = self._scene.addPath(path, pen)
        item.setZValue(30)
        self._sim_overlay_items.append(item)

    def fit_sheet(self) -> None:
        rect = self._scene.sceneRect()
        if not rect.isNull():
            self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)

    def zoom_in(self) -> None:
        self.scale(1.2, 1.2)

    def zoom_out(self) -> None:
        self.scale(1.0 / 1.2, 1.0 / 1.2)

    def zoom_to_instance(self, instance_id: str) -> None:
        item = self._instance_items.get(instance_id)
        if item is not None:
            rect = item.sceneBoundingRect().adjusted(-20, -20, 20, 20)
            self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)

    def zoom_to_instances(self, instance_ids: List[str]) -> None:
        union = QRectF()
        for iid in instance_ids:
            item = self._instance_items.get(iid)
            if item is not None:
                union = union.united(item.sceneBoundingRect()) if not union.isNull() else item.sceneBoundingRect()
        if not union.isNull():
            self.fitInView(union.adjusted(-25, -25, 25, 25), Qt.AspectRatioMode.KeepAspectRatio)

    def select_instance(self, instance_id: str) -> None:
        self._scene.clearSelection()
        item = self._instance_items.get(instance_id)
        if item is not None:
            item.setSelected(True)
            self.instanceSelected.emit(instance_id)

    def select_instances(self, instance_ids: List[str], emit_signal: bool = True) -> int:
        self._scene.clearSelection()
        selected: List[str] = []
        for iid in instance_ids:
            item = self._instance_items.get(iid)
            if item is not None:
                item.setSelected(True)
                selected.append(iid)
        if emit_signal:
            if len(selected) == 1:
                self.instanceSelected.emit(selected[0])
            elif len(selected) > 1:
                self.instancesSelected.emit(selected)
            else:
                self.selectionCleared.emit()
        return len(selected)

    def select_all_instances(self) -> None:
        for item in self._instance_items.values():
            item.setSelected(True)
        sel = self.selected_instance_ids()
        if len(sel) == 1:
            self.instanceSelected.emit(sel[0])
        elif len(sel) > 1:
            self.instancesSelected.emit(sel)

    def clear_selection(self) -> None:
        self._scene.clearSelection()
        self.selectionCleared.emit()

    def selected_instance_ids(self) -> List[str]:
        return [
            item.instance_id
            for item in self._scene.selectedItems()
            if isinstance(item, InstanceGraphicsItem)
        ]

    def _instance_at_view_pos(self, pos: QPoint) -> Optional[InstanceGraphicsItem]:
        for item in self.items(pos):
            if isinstance(item, InstanceGraphicsItem):
                return item
            parent = item.parentItem()
            if isinstance(parent, InstanceGraphicsItem):
                return parent
        return None

    def wheelEvent(self, event: QWheelEvent) -> None:
        factor = 1.15 if event.angleDelta().y() > 0 else 1.0 / 1.15
        self.scale(factor, factor)

    def mouseDoubleClickEvent(self, event) -> None:
        if self._rotate_stage is not None:
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._overview_mode:
            sp = self.mapToScene(event.position().toPoint())
            for sheet_idx, rect in self._sheet_overview_rects:
                if rect.contains(sp):
                    self.sheetOverviewActivated.emit(sheet_idx)
                    event.accept()
                    return
        if event.button() == Qt.MouseButton.LeftButton and not self._measure_mode:
            hit = self._instance_at_view_pos(event.position().toPoint())
            if hit is not None:
                self.select_instance(hit.instance_id)
                self.instanceDoubleClicked.emit(hit.instance_id)
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:
        if self._rotate_stage is not None:
            self.cancel_rotate_mode()
            event.accept()
            return
        hit = self._instance_at_view_pos(event.pos())
        if hit is not None:
            if not hit.isSelected():
                self.select_instance(hit.instance_id)
            self.contextMenuRequested.emit(event.globalPos(), hit.instance_id)
        else:
            self.contextMenuRequested.emit(event.globalPos(), None)
        event.accept()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.MiddleButton:
            self._panning = True
            self._pan_start = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        if self._rotate_stage is not None:
            if event.button() == Qt.MouseButton.RightButton:
                self.cancel_rotate_mode()
                event.accept()
                return
            if event.button() == Qt.MouseButton.LeftButton:
                vp_pos = event.position().toPoint()
                if self._rotate_stage == "select_part":
                    hit = self._instance_at_view_pos(vp_pos)
                    if hit is None:
                        self.rotateStatusChanged.emit(
                            "select_part",
                            "ROTATE: No part under cursor — click directly on a part outline (Esc to cancel).",
                        )
                    elif hit.locked:
                        self.rotateStatusChanged.emit(
                            "select_part",
                            "ROTATE: That part is locked — unlock it (L) first or click another part.",
                        )
                    else:
                        self._rotate_target_ids = [hit.instance_id]
                        self.select_instance(hit.instance_id)
                        self._rotate_stage = "pick_base"
                        self.setCursor(Qt.CursorShape.CrossCursor)
                        self.rotateStatusChanged.emit(
                            "pick_base",
                            "ROTATE (1 part): Click center of rotation point on canvas, or click 'Use Part Center'.",
                        )
                elif self._rotate_stage == "pick_base":
                    sp = self.mapToScene(vp_pos)
                    self.set_rotate_pivot(Point2D(sp.x(), -sp.y()))
                elif self._rotate_stage == "pick_angle":
                    self.commit_rotate_angle()
                event.accept()
                return

        if self._measure_mode and event.button() == Qt.MouseButton.LeftButton:
            sp = self.mapToScene(event.position().toPoint())
            cad_pt = Point2D(sp.x(), -sp.y())
            if self._measure_start is None:
                self._measure_start = cad_pt
                self._clear_measure_overlay()
                self.measureUpdated.emit(f"Measure start: ({cad_pt.x:.2f}, {cad_pt.y:.2f}) mm — click second point")
            else:
                self._update_measure_overlay(self._measure_start, cad_pt)
                dist = self._measure_start.distance_to(cad_pt)
                dx = cad_pt.x - self._measure_start.x
                dy = cad_pt.y - self._measure_start.y
                self.measureUpdated.emit(f"Distance: {dist:.3f} mm  (dX = {dx:.3f} mm, dY = {dy:.3f} mm)")
                self._measure_start = None
            event.accept()
            return

        # Record start positions of movable selected items
        self._drag_start_positions = {
            iid: item.pos() for iid, item in self._instance_items.items()
        }
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._panning:
            delta = event.position() - self._pan_start
            self._pan_start = event.position()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - int(delta.x()))
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - int(delta.y()))
            event.accept()
            return
        vp_pos = event.position().toPoint()
        sp = self.mapToScene(vp_pos)
        cad_pt = Point2D(sp.x(), -sp.y())
        self.cursorMoved.emit(cad_pt.x, cad_pt.y)
        if self._rotate_stage == "pick_angle" and self._rotate_pivot is not None:
            # Ignore tiny 1-5px jitter right after typing an angle, track real mouse movement
            moved_enough = (
                self._rotate_last_mouse_vp is None
                or (vp_pos - self._rotate_last_mouse_vp).manhattanLength() >= 4
            )
            if moved_enough:
                self._rotate_last_mouse_vp = vp_pos
                dx = cad_pt.x - self._rotate_pivot.x
                dy = cad_pt.y - self._rotate_pivot.y
                if math.hypot(dx, dy) > 1e-6:
                    ang = math.degrees(math.atan2(dy, dx))
                    if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                        ang = round(ang / 15.0) * 15.0
                    self._rotate_current_angle = ang
                    self._apply_rotate_preview(ang, cursor_cad=cad_pt)
                    self.rotateAnglePreviewChanged.emit(ang)
            event.accept()
            return
        if self._measure_mode and self._measure_start is not None:
            self._update_measure_overlay(self._measure_start, cad_pt)
            dist = self._measure_start.distance_to(cad_pt)
            self.measureUpdated.emit(f"Measuring: {dist:.2f} mm (click to finish, Esc to exit)")
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.MiddleButton and self._panning:
            self._panning = False
            if self._rotate_stage == "select_part":
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            elif self._rotate_stage in ("pick_base", "pick_angle") or self._measure_mode:
                self.setCursor(Qt.CursorShape.CrossCursor)
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor)
            event.accept()
            return
        if self._rotate_stage is not None:
            event.accept()
            return
        super().mouseReleaseEvent(event)

        # Emit moved signals for any dragged items
        for iid, item in self._instance_items.items():
            old_pos = self._drag_start_positions.get(iid)
            if old_pos is not None and item.pos() != old_pos:
                delta = item.pos() - old_pos
                dx = delta.x()
                dy = -delta.y()
                if self._snap_enabled:
                    step = self._grid_spacing
                    dx = round(dx / step) * step
                    dy = round(dy / step) * step
                self.instanceMoved.emit(iid, dx, dy)
        selected = self.selected_instance_ids()
        if len(selected) == 1:
            self.instanceSelected.emit(selected[0])
        elif len(selected) > 1:
            self.instancesSelected.emit(selected)
        else:
            self.selectionCleared.emit()

    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:
        super().drawBackground(painter, rect)
        if not self._grid_enabled:
            return
        step = self._grid_spacing
        left = math.floor(rect.left() / step) * step
        top = math.floor(rect.top() / step) * step
        pen = QPen(QColor(36, 43, 54), 0.7)
        pen.setCosmetic(True)
        painter.setPen(pen)
        x = left
        while x <= rect.right():
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            x += step
        y = top
        while y <= rect.bottom():
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            y += step
