"""Stage 7 tests: Simulation, CSV/PDF reports reconciliation, machine profiles, postprocessor ABC, and 100-instance performance."""

from __future__ import annotations

import copy
import csv
import time
from pathlib import Path

import pytest

from core.dxf_io import export_sheet_dxf, import_dxf, verify_exported_sheet
from core.models import GeometryState, Job, MachineProfile, NestingSettings, Sheet
from core.nesting import nest_job, validate_sheet_placements
from core.parts import add_part_to_job
from core.plasma import prepare_job_plasma
from core.postprocessors import PostProcessor
from core.profiles import load_machine_profile, save_machine_profile
from core.reports import DISCLAIMER, build_job_report, export_report_csv, export_report_pdf
from core.simulation import SimulationPlayer, build_sheet_simulation
from tests.fixtures.make_fixtures import make_all_fixtures


@pytest.fixture(scope="module")
def dxf_fixtures(tmp_path_factory) -> dict[str, Path]:
    return make_all_fixtures(tmp_path_factory.mktemp("dxf_stage7"))


def test_stage7_simulation_matches_cutop_order(dxf_fixtures):
    job = Job(
        name="SimJob",
        sheets=[Sheet(index=1, width=600.0, height=400.0, edge_margin=15.0)],
        machine_profile=MachineProfile(kerf_width=1.0),
    )
    add_part_to_job(job, import_dxf(dxf_fixtures["rect_with_holes"], part_name="Plate"), quantity=2)
    assert nest_job(job).success
    _, ops = prepare_job_plasma(job)

    segs = build_sheet_simulation(job, job.sheets[0].id)
    assert len(segs) > 0
    assert any(s.is_rapid for s in segs)
    assert any(not s.is_rapid for s in segs)

    # Sequence numbers encountered in simulation must be monotonically non-decreasing and match CutOp order
    seen_op_order = []
    for s in segs:
        if not seen_op_order or seen_op_order[-1] != s.sequence_number:
            seen_op_order.append(s.sequence_number)
    expected_order = [op.sequence_number for op in sorted(ops, key=lambda o: o.sequence_number)]
    assert seen_op_order == expected_order

    # Player step forward / step back / stop
    player = SimulationPlayer(segs)
    s1 = player.step_forward()
    assert s1 == segs[0]
    s2 = player.step_forward()
    assert s2 == segs[1]
    sb = player.step_back()
    assert sb == segs[1]
    assert player.index == 1
    player.stop()
    assert player.index == 0


def test_stage7_reports_reconcile_with_manifest_and_time_policy(dxf_fixtures, tmp_path):
    profile = load_machine_profile(Path("profiles/example_plasma.json"))
    assert "Example" in profile.name
    assert profile.cut_speed_mm_min is None

    job = Job(
        name="ReportJob",
        sheets=[Sheet(index=1, width=600.0, height=400.0, edge_margin=15.0)],
        machine_profile=profile,
    )
    add_part_to_job(job, import_dxf(dxf_fixtures["rect_100x50"], part_name="R"), quantity=3)
    add_part_to_job(job, import_dxf(dxf_fixtures["circle_50"], part_name="C"), quantity=2)
    assert nest_job(job).success
    prepare_job_plasma(job)

    exp = export_sheet_dxf(job, job.sheets[0], tmp_path, geometry_state=GeometryState.CUTTING)
    assert verify_exported_sheet(exp.dxf_path, exp.manifest_path).passed is True

    rep = build_job_report(job)
    assert rep.total_required == 5
    assert rep.total_nested == 5
    # Reconcile sheet instance count with manifest
    assert rep.sheets[0].instance_count == len(exp.manifest["instances"])
    # Without speed & pierce delay, cutting time MUST say "not available"
    assert rep.estimated_time_str == "not available"
    assert rep.sheets[0].estimated_time_str == "not available"

    csv_path = export_report_csv(rep, tmp_path / "report.csv")
    pdf_path = export_report_pdf(rep, tmp_path / "report.pdf")
    assert csv_path.exists() and csv_path.stat().st_size > 0
    assert pdf_path.exists() and pdf_path.stat().st_size > 500

    csv_text = csv_path.read_text(encoding="utf-8")
    assert DISCLAIMER in csv_text
    assert "not available" in csv_text

    # Now configure speed & pierce delay -> cutting time must be calculated
    job.machine_profile.cut_speed_mm_min = 2400.0
    job.machine_profile.pierce_delay_s = 0.5
    rep2 = build_job_report(job)
    assert rep2.estimated_time_str != "not available"
    assert "s)" in rep2.estimated_time_str


def test_stage7_postprocessor_interface_is_abstract():
    with pytest.raises(TypeError):
        PostProcessor()  # type: ignore[abstract]


def test_stage7_performance_100_instances_10_distinct_parts(dxf_fixtures):
    """Target: 100 instances across 10 distinct parts nested on 2500x1250 sheet series within time limit."""
    base_keys = ["rect_100x50", "rect_with_holes", "l_bracket_arcs", "circle_50", "bulge_polyline"]
    loaded = [import_dxf(dxf_fixtures[k], part_name=k) for k in base_keys]

    job = Job(
        name="Perf100",
        sheets=[Sheet(index=1, width=2500.0, height=1250.0, edge_margin=10.0)],
        nesting_settings=NestingSettings(part_gap=5.0, sheet_edge_margin=10.0, seed=42, time_limit_s=15.0),
    )

    # Create 10 distinct parts, 10 instances each = 100 instances
    for idx in range(10):
        p = copy.deepcopy(loaded[idx % len(loaded)])
        p.id = f"perf-part-{idx}"
        p.name = f"Part_{idx + 1}"
        add_part_to_job(job, p, quantity=10)

    t0 = time.perf_counter()
    res = nest_job(job)
    elapsed = time.perf_counter() - t0

    assert res.success is True, res.errors
    assert res.placed_count == 100
    assert res.required_count == 100
    assert elapsed < 15.0, f"100-instance nest exceeded 15s limit: {elapsed:.2f}s"

    for s in job.sheets:
        assert validate_sheet_placements(job, s) == []
    print(f"\n[PERF] 100 instances / 10 parts nested in {elapsed:.2f}s across {res.sheets_used} sheet(s)")

