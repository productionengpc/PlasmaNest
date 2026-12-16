"""Tests for exact arbitrary-pivot rotation math and AutoCAD-style interactive Rotate workflows."""

from __future__ import annotations

import math
import os
from pathlib import Path

import pytest

from core.geometry import LineSeg, Point2D, Transform2D, rotate_transform_about_point
from core.models import Contour, Job, SourcePart
from core.parts import add_part_to_job, apply_instance_transform


def _expected_rotated_point(q: Point2D, cx: float, cy: float, delta_deg: float) -> Point2D:
    rad = math.radians(delta_deg)
    c = math.cos(rad)
    s = math.sin(rad)
    return Point2D(
        cx + (q.x - cx) * c - (q.y - cy) * s,
        cy + (q.x - cx) * s + (q.y - cy) * c,
    )


@pytest.mark.parametrize("mirrored", [False, True])
@pytest.mark.parametrize("init_rot", [0.0, 27.5, 135.0, 270.0])
@pytest.mark.parametrize("delta_deg", [30.0, -45.0, 90.0, 180.0, 217.3])
def test_rotate_transform_about_point_exact(mirrored: bool, init_rot: float, delta_deg: float) -> None:
    tf = Transform2D(x=120.0, y=85.0, rotation_deg=init_rot, mirrored=mirrored)
    cx, cy = 200.0, 150.0
    new_tf = rotate_transform_about_point(tf, cx, cy, delta_deg)

    sample_src_pts = [
        Point2D(0.0, 0.0),
        Point2D(50.0, 0.0),
        Point2D(50.0, 30.0),
        Point2D(-15.5, 42.25),
    ]
    for p in sample_src_pts:
        before = tf.apply_point(p)
        after = new_tf.apply_point(p)
        expected = _expected_rotated_point(before, cx, cy, delta_deg)
        assert after.x == pytest.approx(expected.x, abs=1e-9)
        assert after.y == pytest.approx(expected.y, abs=1e-9)

    # Rotating by -delta_deg around the same pivot returns to original points
    back_tf = rotate_transform_about_point(new_tf, cx, cy, -delta_deg)
    for p in sample_src_pts:
        orig = tf.apply_point(p)
        restored = back_tf.apply_point(p)
        assert restored.x == pytest.approx(orig.x, abs=1e-9)
        assert restored.y == pytest.approx(orig.y, abs=1e-9)


def _make_rect_job() -> tuple[Job, str]:
    job = Job(name="RotateTest")
    pts = [Point2D(0, 0), Point2D(100, 0), Point2D(100, 50), Point2D(0, 50)]
    prims = [LineSeg(pts[i], pts[(i + 1) % 4]) for i in range(4)]
    c = Contour(primitives=prims, closed=True)
    part = SourcePart(name="Bracket", contours=[c], quantity=1)
    insts = add_part_to_job(job, part, quantity=1)
    inst = insts[0]
    inst.sheet_id = job.sheets[0].id
    apply_instance_transform(job, inst.id, Transform2D(x=100.0, y=100.0, rotation_deg=0.0))
    return job, inst.id


def test_interactive_rotate_noun_verb_and_verb_noun_and_undo(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    job, iid = _make_rect_job()
    win = MainWindow(job=job, recovery_dir=tmp_path / "rec")
    win.show()
    app.processEvents()

    try:
        # 1) NOUN-VERB: select part first -> click Rotate -> directly asks for base point
        win.workspace.select_instance(iid)
        win._start_interactive_rotate()
        assert win.workspace.is_rotating
        assert win.workspace.rotate_stage == "pick_base"
        assert win.rotate_bar.isVisible()
        assert win.btn_rotate_use_center.isVisible()

        # Pick corner (100, 100) as pivot -> enters pick_angle
        assert win.workspace.set_rotate_pivot(Point2D(100.0, 100.0))
        assert win.workspace.rotate_stage == "pick_angle"
        assert win.rotate_angle_spin.isVisible()

        # Type 90° and press Enter (Apply)
        win.rotate_angle_spin.setValue(90.0)
        assert win.workspace._instance_items[iid].rotation() == pytest.approx(-90.0, abs=1e-6)
        QTest.keyClick(win.rotate_angle_spin, Qt.Key.Key_Return)
        app.processEvents()

        assert not win.workspace.is_rotating
        assert not win.rotate_bar.isVisible()
        inst = win.job.instances[iid]
        # Corner (100, 100) was pivot -> stays at (100, 100); rotation is 90°
        assert inst.transform.x == pytest.approx(100.0, abs=1e-6)
        assert inst.transform.y == pytest.approx(100.0, abs=1e-6)
        assert inst.transform.rotation_deg == pytest.approx(90.0, abs=1e-6)
        # Opposite corner (200, 150) rotated +90° CCW around (100, 100) -> (50, 200)
        p_opp = inst.transform.apply_point(Point2D(100.0, 50.0))
        assert p_opp.x == pytest.approx(50.0, abs=1e-6)
        assert p_opp.y == pytest.approx(200.0, abs=1e-6)

        # Undo restores original transform
        win._on_undo()
        assert win.job.instances[iid].transform.rotation_deg == pytest.approx(0.0, abs=1e-6)
        assert win.job.instances[iid].transform.x == pytest.approx(100.0, abs=1e-6)
        assert win.job.instances[iid].transform.y == pytest.approx(100.0, abs=1e-6)

        # 2) VERB-NOUN: clear selection -> click Rotate -> asks to select part -> pick part -> Use Part Center -> commit 45°
        win.workspace.clear_selection()
        win._start_interactive_rotate()
        assert win.workspace.rotate_stage == "select_part"
        assert not win.btn_rotate_use_center.isVisible()

        # Simulate actual mouse click on the part's top edge in viewport coords!
        vp_pt = win.workspace.mapFromScene(150.0, -100.0)
        QTest.mouseClick(win.workspace.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, vp_pt)
        app.processEvents()
        assert win.workspace.rotate_stage == "pick_base"
        assert win.workspace.rotate_target_ids == [iid]

        # Use Part Center button -> center of [100..200] x [100..150] is (150, 125)
        win._on_rotate_use_part_center()
        assert win.workspace.rotate_stage == "pick_angle"
        assert win.workspace.rotate_pivot is not None
        assert win.workspace.rotate_pivot.x == pytest.approx(150.0, abs=1e-3)
        assert win.workspace.rotate_pivot.y == pytest.approx(125.0, abs=1e-3)

        win.rotate_angle_spin.setValue(45.0)
        win._on_rotate_bar_apply()
        app.processEvents()

        # Verify center point (50, 25) in local coords (which was at (150, 125)) stayed fixed at (150, 125)
        inst = win.job.instances[iid]
        center_after = inst.transform.apply_point(Point2D(50.0, 25.0))
        assert center_after.x == pytest.approx(150.0, abs=1e-6)
        assert center_after.y == pytest.approx(125.0, abs=1e-6)
        assert inst.transform.rotation_deg == pytest.approx(45.0, abs=1e-6)

        # 3) Cancel with Escape leaves transform untouched and resets visual preview
        tf_before_cancel = inst.transform
        win.workspace.select_instance(iid)
        win._start_interactive_rotate()
        win._on_rotate_use_part_center()
        win.rotate_angle_spin.setValue(60.0)
        QTest.keyClick(win.rotate_angle_spin, Qt.Key.Key_Escape)
        app.processEvents()
        assert not win.workspace.is_rotating
        assert not win.rotate_bar.isVisible()
        assert win.workspace._instance_items[iid].rotation() == pytest.approx(0.0, abs=1e-6)
        assert win.job.instances[iid].transform == tf_before_cancel
    finally:
        win._mark_dirty(False)
        win.close()
