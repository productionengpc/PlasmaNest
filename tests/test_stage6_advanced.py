"""Stage 6 tests: Common-line, microjoints, heat spread & skeleton stability, keepouts/defects, remnants, marking, hole nesting."""

from __future__ import annotations

from pathlib import Path

import ezdxf
import pytest

from core.dxf_io import export_sheet_dxf, import_dxf, verify_exported_sheet
from core.geometry import Transform2D
from core.models import (
    GeometryState,
    Job,
    MachineProfile,
    NestingSettings,
    Sheet,
    Zone,
)
from core.nesting import nest_job, validate_sheet_placements
from core.parts import add_part_to_job, apply_instance_transform
from core.plasma import check_skeleton_stability, prepare_job_plasma, reorder_sheet_cut_ops
from tests.fixtures.make_fixtures import make_all_fixtures


@pytest.fixture(scope="module")
def dxf_fixtures(tmp_path_factory) -> dict[str, Path]:
    return make_all_fixtures(tmp_path_factory.mktemp("dxf_stage6"))


def test_stage6_common_line_prevents_double_cut_and_keeps_layer_contract(dxf_fixtures, tmp_path):
    job = Job(
        name="CommonLineJob",
        sheets=[Sheet(index=1, width=500.0, height=300.0, edge_margin=15.0)],
        nesting_settings=NestingSettings(part_gap=0.0, enable_common_line=True),
        machine_profile=MachineProfile(kerf_width=0.0),
    )
    add_part_to_job(job, import_dxf(dxf_fixtures["rect_100x50"], part_name="Block"), quantity=2)
    inst0, inst1 = list(job.instances.values())
    inst0.sheet_id = job.sheets[0].id
    inst1.sheet_id = job.sheets[0].id
    # Place side-by-side sharing the vertical edge x=120
    apply_instance_transform(job, inst0.id, Transform2D(20.0, 20.0, 0.0, False))
    apply_instance_transform(job, inst1.id, Transform2D(120.0, 20.0, 0.0, False))

    prepare_job_plasma(job)

    # Second instance must have its shared edge removed (3 profile edges instead of 4)
    p_counts = sorted([len(inst0.kerf_contours[0].primitives), len(inst1.kerf_contours[0].primitives)])
    assert p_counts == [3, 4]

    exp = export_sheet_dxf(job, job.sheets[0], tmp_path, geometry_state=GeometryState.CUTTING)
    assert len(exp.manifest["common_line_segments"]) >= 1
    ver = verify_exported_sheet(exp.dxf_path, exp.manifest_path)
    assert ver.passed is True, ver.errors


def test_stage6_microjoints_split_edges_and_keep_layer_contract(dxf_fixtures, tmp_path):
    job = Job(
        name="MicrojointJob",
        sheets=[Sheet(index=1, width=500.0, height=300.0, edge_margin=15.0)],
        nesting_settings=NestingSettings(enable_microjoints=True, microjoint_count=2, microjoint_length=2.0),
        machine_profile=MachineProfile(kerf_width=1.0),
    )
    add_part_to_job(job, import_dxf(dxf_fixtures["rect_100x50"], part_name="TabPart"), quantity=1)
    assert nest_job(job).success
    prepare_job_plasma(job)

    inst = next(iter(job.instances.values()))
    assert len(inst.microjoints) == 2
    # 4 rectangle edges with 2 split edges = 6 primitives
    assert len(inst.kerf_contours[0].primitives) == 6

    exp = export_sheet_dxf(job, job.sheets[0], tmp_path, geometry_state=GeometryState.CUTTING)
    ver = verify_exported_sheet(exp.dxf_path, exp.manifest_path)
    assert ver.passed is True, ver.errors

    # Disabling microjoints and re-running plasma prep must completely remove microjoints & restore closed edges
    job.nesting_settings.enable_microjoints = False
    prepare_job_plasma(job)
    assert len(inst.microjoints) == 0
    assert len(inst.kerf_contours[0].primitives) == 4
    exp2 = export_sheet_dxf(job, job.sheets[0], tmp_path, geometry_state=GeometryState.CUTTING)
    ver2 = verify_exported_sheet(exp2.dxf_path, exp2.manifest_path)
    assert ver2.passed is True, ver2.errors


def test_stage6_heat_spread_and_skeleton_stability_warning(dxf_fixtures, tmp_path):
    job = Job(
        name="HeatJob",
        sheets=[Sheet(index=1, width=800.0, height=500.0, edge_margin=15.0)],
        nesting_settings=NestingSettings(enable_heat_spread=True, part_gap=10.0),
        machine_profile=MachineProfile(kerf_width=1.0),
    )
    add_part_to_job(job, import_dxf(dxf_fixtures["rect_with_holes"], part_name="HeatPlate"), quantity=2)
    assert nest_job(job).success
    issues, ops = prepare_job_plasma(job)
    assert not any(i.code == "unsafe_release_order" for i in issues)

    # Deliberately reverse sequence so external cuts before internal -> must trigger warning!
    rev_ids = [op.id for op in sorted(ops, key=lambda o: -o.sequence_number)]
    reorder_sheet_cut_ops(job, job.sheets[0].id, rev_ids)
    warnings = check_skeleton_stability(job, job.sheets[0].id)
    assert any(w.code == "unsafe_release_order" for w in warnings)


def test_stage6_remnant_keepout_defect_and_marking(dxf_fixtures, tmp_path):
    # Irregular L-shaped remnant with a keep-out rectangle and a defect circle
    remnant = Sheet(
        index=1,
        width=600.0,
        height=400.0,
        edge_margin=10.0,
        material="Mild Steel",
        thickness=6.0,
        is_remnant=True,
        remnant_polygon=[(0, 0), (600, 0), (600, 200), (300, 200), (300, 400), (0, 400)],
        remnant_source_job="PrevJob_01",
        remnant_date="2026-12-01",
        keepout_zones=[Zone(kind="keepout", shape="rect", params={"x": 10, "y": 10, "w": 80, "h": 80})],
        defect_zones=[Zone(kind="defect", shape="circle", params={"cx": 200, "cy": 100, "r": 25})],
    )
    job = Job(
        name="RemnantJob",
        sheets=[remnant],
        nesting_settings=NestingSettings(part_gap=8.0, keepout_clearance=5.0, enable_marking=True),
        machine_profile=MachineProfile(kerf_width=1.0),
    )
    part = import_dxf(dxf_fixtures["rect_100x50"], part_name="Bracket")
    part.marking_text = "PN-100-REV-A"
    add_part_to_job(job, part, quantity=3)

    res = nest_job(job)
    assert res.success
    assert validate_sheet_placements(job, job.sheets[0]) == []

    prepare_job_plasma(job)
    exp = export_sheet_dxf(job, job.sheets[0], tmp_path, geometry_state=GeometryState.CUTTING)
    ver = verify_exported_sheet(exp.dxf_path, exp.manifest_path)
    assert ver.passed is True, ver.errors

    # Verify marking text sits on _MARKING layer
    doc = ezdxf.readfile(str(exp.dxf_path))
    marking_texts = [e for e in doc.modelspace() if e.dxf.layer == "_MARKING"]
    assert len(marking_texts) == 3


def test_stage6_hole_nesting_places_small_part_inside_large_hole(tmp_path):
    # Create a frame part (200x200 with 120x120 square hole) and a small 50x50 part
    frame_dxf = tmp_path / "frame.dxf"
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (200, 0), (200, 200), (0, 200)], close=True)
    msp.add_lwpolyline([(40, 40), (160, 40), (160, 160), (40, 160)], close=True)
    doc.saveas(str(frame_dxf))

    small_dxf = tmp_path / "small.dxf"
    doc2 = ezdxf.new("R2010")
    doc2.header["$INSUNITS"] = 4
    doc2.modelspace().add_lwpolyline([(0, 0), (50, 0), (50, 50), (0, 50)], close=True)
    doc2.saveas(str(small_dxf))

    # Tight 230x230 sheet: frame alone takes 200x200, so small 50x50 ONLY fits on sheet 1 via hole nesting!
    job = Job(
        name="HoleNestJob",
        sheets=[Sheet(index=1, width=230.0, height=230.0, edge_margin=10.0)],
        nesting_settings=NestingSettings(part_gap=5.0, hole_clearance=5.0, enable_hole_nesting=True),
        machine_profile=MachineProfile(kerf_width=1.0),
    )
    add_part_to_job(job, import_dxf(frame_dxf, part_name="Frame"), quantity=1)
    add_part_to_job(job, import_dxf(small_dxf, part_name="Insert"), quantity=1)

    res = nest_job(job)
    assert res.success
    assert res.sheets_used == 1  # Both fit on 1 sheet because Insert nested inside Frame's hole!
    assert validate_sheet_placements(job, job.sheets[0]) == []

    prepare_job_plasma(job)
    exp = export_sheet_dxf(job, job.sheets[0], tmp_path, geometry_state=GeometryState.CUTTING)
    ver = verify_exported_sheet(exp.dxf_path, exp.manifest_path)
    assert ver.passed is True, ver.errors

