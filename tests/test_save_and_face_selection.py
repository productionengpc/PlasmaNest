"""Tests for native folder+filename Save/Export dialogs and Top/Bottom multi-face DXF selection."""

from __future__ import annotations

import os
from pathlib import Path

import ezdxf
import pytest

from core.dxf_io import export_sheet_dxf
from core.dxf_io.importer import (
    filter_part_contours,
    import_dxf,
    inspect_dxf_faces,
    select_face_contour_ids,
)
from core.models import ContourRole, GeometryState, Job, Sheet
from core.parts import add_part_to_job, apply_instance_transform
from core.geometry import Transform2D


def _write_two_face_3d_dxf(path: Path) -> Path:
    """Create a 3D DXF with different Top (Z=5, 100x60 + hole) and Bottom (Z=0, 120x80 + hole) faces + vertical edges."""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # mm
    msp = doc.modelspace()

    # Bottom face at Z=0: 120x80 rectangle + R10 hole at (60, 40)
    bpts = [(0, 0, 0), (120, 0, 0), (120, 80, 0), (0, 80, 0)]
    for i in range(4):
        msp.add_line(bpts[i], bpts[(i + 1) % 4])
    msp.add_circle((60, 40, 0), 10.0)

    # Top face at Z=5: 100x60 rectangle offset to (10..110, 10..70) + R6 hole at (60, 40)
    tpts = [(10, 10, 5), (110, 10, 5), (110, 70, 5), (10, 70, 5)]
    for i in range(4):
        msp.add_line(tpts[i], tpts[(i + 1) % 4])
    msp.add_circle((60, 40, 5), 6.0)

    # Connecting sloped/vertical edges between bottom & top faces
    for bp, tp in zip(bpts, tpts):
        msp.add_line(bp, tp)

    doc.saveas(str(path))
    return path


def _write_two_face_flat_2d_dxf(path: Path) -> Path:
    """Create a flattened Z=0 DXF containing two different face contours (Bottom 120x80 and Top 80x50 + hole)."""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()

    # Face A (Bottom): 120x80 at (0..120, 0..80)
    apts = [(0, 0), (120, 0), (120, 80), (0, 80)]
    for i in range(4):
        msp.add_line(apts[i], apts[(i + 1) % 4])

    # Face B (Top): 80x50 placed beside it at (150..230, 0..50) with an R5 hole at (190, 25)
    bpts = [(150, 0), (230, 0), (230, 50), (150, 50)]
    for i in range(4):
        msp.add_line(bpts[i], bpts[(i + 1) % 4])
    msp.add_circle((190, 25), 5.0)

    doc.saveas(str(path))
    return path


def test_3d_two_face_dxf_inspect_and_single_face_export(tmp_path: Path) -> None:
    dxf_path = _write_two_face_3d_dxf(tmp_path / "stepped_part.dxf")
    summary = inspect_dxf_faces(dxf_path)

    assert len(summary.z_planes) == 2
    assert summary.z_planes[0].z_mm == pytest.approx(5.0)
    assert "Top Face" in summary.z_planes[0].label
    assert summary.z_planes[1].z_mm == pytest.approx(0.0)
    assert "Bottom Face" in summary.z_planes[1].label
    assert summary.connecting_edge_count == 4

    # Importing Top Face only excludes Bottom Face and all 4 connecting edges
    top_part = import_dxf(dxf_path, z_level=5.0)
    assert top_part.width == pytest.approx(100.0, abs=0.1)
    assert top_part.height == pytest.approx(60.0, abs=0.1)
    assert len(top_part.contours) == 2  # 1 outer + 1 hole
    assert top_part.validation_status == "valid"

    # Importing Bottom Face only keeps 120x80 + hole
    bot_part = import_dxf(dxf_path, z_level=0.0)
    assert bot_part.width == pytest.approx(120.0, abs=0.1)
    assert bot_part.height == pytest.approx(80.0, abs=0.1)
    assert len(bot_part.contours) == 2

    # Export sheet DXF with Top Face only and confirm ONLY Top Face geometry is written
    job = Job(name="TopFaceOnly", sheets=[Sheet(index=1, width=500.0, height=500.0)])
    inst = add_part_to_job(job, top_part, quantity=1)[0]
    inst.sheet_id = job.sheets[0].id
    apply_instance_transform(job, inst.id, Transform2D(x=50.0, y=50.0))

    exp = export_sheet_dxf(job, job.sheets[0], tmp_path / "out", geometry_state=GeometryState.NESTING)
    doc = ezdxf.readfile(str(exp.dxf_path))
    part_ents = [e for e in doc.modelspace() if not e.dxf.layer.startswith("_")]
    # Should have ONLY 1 closed outer LWPOLYLINE (100x60) + 1 inner CIRCLE (R=6) = 2 entities (no bottom face!)
    assert len(part_ents) == 2
    circles = [e for e in part_ents if e.dxftype() == "CIRCLE"]
    assert len(circles) == 1
    assert circles[0].dxf.radius == pytest.approx(6.0, abs=0.05)


def test_flat_2d_two_face_contour_selection(tmp_path: Path) -> None:
    dxf_path = _write_two_face_flat_2d_dxf(tmp_path / "flat_two_faces.dxf")
    part = import_dxf(dxf_path)
    assert len(part.contours) == 3  # Face A + Face B + Face B's hole

    # Find Face B (80x50) and keep ONLY Face B + its hole
    face_b = next(c for c in part.contours if abs((c.bbox()[2] - c.bbox()[0]) - 80.0) < 0.5)
    kept_ids = select_face_contour_ids(part.contours, face_b.id)
    assert len(kept_ids) == 2

    filter_part_contours(part, kept_ids, update_untouched=True)
    assert len(part.contours) == 2
    assert part.width == pytest.approx(80.0, abs=0.1)
    assert part.height == pytest.approx(50.0, abs=0.1)
    roles = {c.role for c in part.contours}
    assert roles == {ContourRole.EXTERNAL, ContourRole.INTERNAL}


def test_import_preview_dialog_defaults_to_single_top_face(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from app.ui.import_dialog import ImportPreviewDialog

    _app = QApplication.instance() or QApplication([])
    dxf_path = _write_two_face_3d_dxf(tmp_path / "stepped_ui.dxf")
    dlg = ImportPreviewDialog(dxf_path)
    try:
        assert not dlg.face_combo.isHidden()
        assert dlg.face_combo.currentIndex() == 0  # Top Face selected by default
        assert dlg.part is not None
        assert dlg.part.width == pytest.approx(100.0, abs=0.1)
        assert dlg.part.height == pytest.approx(60.0, abs=0.1)

        # Switching to Bottom Face switches geometry cleanly
        dlg.face_combo.setCurrentIndex(1)
        assert dlg.part.width == pytest.approx(120.0, abs=0.1)
        assert dlg.part.height == pytest.approx(80.0, abs=0.1)
    finally:
        dlg.close()


def test_first_save_and_export_prompt_for_folder_and_filename(tmp_path: Path, monkeypatch) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

    from app.ui.export_dialog import ExportDxfDialog
    from app.ui.main_window import MainWindow

    _app = QApplication.instance() or QApplication([])
    win = MainWindow(job=Job(name="UntitledJob"), recovery_dir=tmp_path / "rec")

    captured_start_paths = []
    target_job_file = tmp_path / "custom_folder" / "MyBracketOrder.nestjob"
    target_job_file.parent.mkdir(parents=True, exist_ok=True)

    def fake_save_file_name(parent, caption, dir_arg, filter_str):
        captured_start_paths.append(dir_arg)
        return (str(target_job_file), filter_str)

    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(fake_save_file_name))
    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.StandardButton.Ok)

    try:
        # 1) First-time Save must NOT pre-fill "UntitledJob" and must save to chosen folder + name
        assert win._on_save_job() is True
        assert len(captured_start_paths) == 1
        assert "UntitledJob" not in captured_start_paths[0]
        assert target_job_file.is_file()
        assert win.job.name == "MyBracketOrder"
        assert win.job.file_path == str(target_job_file)

        # 2) Second Save saves directly in place without opening the Save dialog again
        win._mark_dirty(True)
        assert win._on_save_job() is True
        assert len(captured_start_paths) == 1

        # 3) ExportDxfDialog for an unnamed job starts with empty file name (never UntitledJob)
        unsaved_dlg = ExportDxfDialog(Job(name="UntitledJob"))
        assert unsaved_dlg.name_edit.text() == ""
        unsaved_dlg.close()

        # 4) ExportDxfDialog for the saved job uses the saved folder & real job name
        saved_dlg = ExportDxfDialog(win.job)
        assert saved_dlg.name_edit.text() == "MyBracketOrder"
        assert Path(saved_dlg.dir_edit.text()) == target_job_file.parent
        assert saved_dlg.chk_include_sheet.isChecked() is True
        assert saved_dlg.chk_include_margin.isChecked() is True
        saved_dlg.close()
    finally:
        win._mark_dirty(False)
        win.close()


@pytest.mark.parametrize(
    ("include_sheet", "include_margin"),
    [(True, True), (True, False), (False, True), (False, False)],
)
def test_export_sheet_and_margin_toggles(tmp_path: Path, include_sheet: bool, include_margin: bool) -> None:
    from core.dxf_io import verify_exported_sheet

    dxf_in = _write_two_face_3d_dxf(tmp_path / "part.dxf")
    part = import_dxf(dxf_in, z_level=5.0)
    job = Job(name="SheetMarginOpt", sheets=[Sheet(index=1, width=600.0, height=400.0, edge_margin=10.0)])
    inst = add_part_to_job(job, part, quantity=1)[0]
    inst.sheet_id = job.sheets[0].id
    apply_instance_transform(job, inst.id, Transform2D(x=50.0, y=50.0))

    exp = export_sheet_dxf(
        job,
        job.sheets[0],
        tmp_path / f"out_{include_sheet}_{include_margin}",
        geometry_state=GeometryState.NESTING,
        include_sheet=include_sheet,
        include_margin=include_margin,
    )
    ver = verify_exported_sheet(exp.dxf_path, exp.manifest_path)
    assert ver.passed is True, ver.errors

    doc = ezdxf.readfile(str(exp.dxf_path))
    layer_names = {l.dxf.name for l in doc.layers}
    sheet_ents = [e for e in doc.modelspace() if e.dxf.layer == "_SHEET"]
    margin_ents = [e for e in doc.modelspace() if e.dxf.layer == "_MARGIN"]

    assert ("_SHEET" in layer_names) is include_sheet
    assert (len(sheet_ents) > 0) is include_sheet
    assert ("_MARGIN" in layer_names) is include_margin
    assert (len(margin_ents) > 0) is include_margin

