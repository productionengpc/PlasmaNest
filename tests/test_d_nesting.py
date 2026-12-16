"""Stage 2 (Test D): Irregular nesting, overflow, spacing, determinism, property tests, worker cancel, undo/redo."""

from __future__ import annotations

import copy
import math
import random
import time
from pathlib import Path

import pytest

from core.commands import (
    CommandStack,
    LockInstanceCommand,
    MoveInstanceSheetCommand,
    TransformInstanceCommand,
)
from core.dxf_io.importer import import_dxf
from core.geometry import Transform2D
from core.models import Job, NestingSettings, Sheet
from core.nesting import NestingWorker, nest_job, validate_sheet_placements
from core.parts import add_part_to_job
from tests.fixtures.make_fixtures import make_all_fixtures


@pytest.fixture(scope="module")
def dxf_fixtures(tmp_path_factory) -> dict[str, Path]:
    return make_all_fixtures(tmp_path_factory.mktemp("dxf_stage2"))


def test_d_irregular_nesting_and_overflow(dxf_fixtures):
    job = Job(
        name="MultiSheetTest",
        sheets=[Sheet(index=1, width=300.0, height=200.0, edge_margin=10.0)],
        nesting_settings=NestingSettings(part_gap=5.0, sheet_edge_margin=10.0, seed=7, time_limit_s=5.0),
    )
    p_rect = import_dxf(dxf_fixtures["rect_100x50"], part_name="Rect")
    p_l = import_dxf(dxf_fixtures["l_bracket_arcs"], part_name="LBracket")
    p_circ = import_dxf(dxf_fixtures["circle_50"], part_name="Disc")

    add_part_to_job(job, p_rect, quantity=6)
    add_part_to_job(job, p_l, quantity=4)
    add_part_to_job(job, p_circ, quantity=4)

    res = nest_job(job)
    assert res.success is True
    assert res.placed_count == res.required_count == 14
    assert res.sheets_used >= 2  # Must overflow 300x200 sheet

    # Exact validation on every sheet
    for sheet in job.sheets:
        assert validate_sheet_placements(job, sheet) == []


def test_d_determinism_same_seed_same_result(dxf_fixtures):
    def make_job():
        j = Job(
            name="DetJob",
            sheets=[Sheet(index=1, width=600.0, height=400.0, edge_margin=10.0)],
            nesting_settings=NestingSettings(part_gap=5.0, sheet_edge_margin=10.0, seed=12345, time_limit_s=2.0),
        )
        add_part_to_job(j, import_dxf(dxf_fixtures["rect_100x50"], part_name="R"), quantity=5)
        add_part_to_job(j, import_dxf(dxf_fixtures["l_bracket_arcs"], part_name="L"), quantity=3)
        add_part_to_job(j, import_dxf(dxf_fixtures["bulge_polyline"], part_name="B"), quantity=3)
        return j

    j1 = make_job()
    j2 = copy.deepcopy(j1)
    r1 = nest_job(j1)
    r2 = nest_job(j2)
    assert r1.success and r2.success
    for iid in j1.instances:
        t1 = j1.instances[iid].transform
        t2 = j2.instances[iid].transform
        assert math.isclose(t1.x, t2.x, abs_tol=1e-6)
        assert math.isclose(t1.y, t2.y, abs_tol=1e-6)
        assert math.isclose(t1.rotation_deg, t2.rotation_deg, abs_tol=1e-6)
        assert t1.mirrored == t2.mirrored


def test_d_rotation_limits_and_mirror_guard(dxf_fixtures):
    job = Job(
        name="RotMirror",
        sheets=[Sheet(index=1, width=500.0, height=300.0, edge_margin=10.0)],
        nesting_settings=NestingSettings(part_gap=5.0, seed=11, time_limit_s=2.0),
    )
    p = import_dxf(dxf_fixtures["l_bracket_arcs"], part_name="FixedRot")
    p.allowed_rotations = [0.0, 180.0]
    p.mirror_allowed = False
    add_part_to_job(job, p, quantity=4)

    res = nest_job(job)
    assert res.success
    for inst in job.instances.values():
        assert inst.transform.rotation_deg in (0.0, 180.0)
        assert inst.transform.mirrored is False


def test_d_property_random_jobs_zero_overlap_zero_oob(dxf_fixtures):
    """Property test over 15 randomized multi-part jobs asserting zero overlaps, zero OOB, and placed == required."""
    rng = random.Random(2026)
    fixture_keys = ["rect_100x50", "rect_with_holes", "l_bracket_arcs", "circle_50", "bulge_polyline"]
    loaded = {k: import_dxf(dxf_fixtures[k], part_name=k) for k in fixture_keys}

    for trial in range(15):
        sw = rng.choice([400.0, 600.0, 800.0])
        sh = rng.choice([300.0, 450.0, 600.0])
        gap = rng.choice([2.0, 5.0, 8.0])
        margin = rng.choice([5.0, 10.0])
        job = Job(
            name=f"Rand_{trial}",
            sheets=[Sheet(index=1, width=sw, height=sh, edge_margin=margin)],
            nesting_settings=NestingSettings(
                part_gap=gap,
                sheet_edge_margin=margin,
                seed=trial + 100,
                time_limit_s=1.0,
            ),
        )
        chosen = rng.sample(fixture_keys, k=rng.randint(2, 4))
        total_req = 0
        for k in chosen:
            p = copy.deepcopy(loaded[k])
            qty = rng.randint(1, 4)
            total_req += qty
            add_part_to_job(job, p, quantity=qty)

        res = nest_job(job)
        assert res.success, f"Trial {trial} failed: {res.errors}"
        assert res.placed_count == res.required_count == total_req
        for s in job.sheets:
            errs = validate_sheet_placements(job, s)
            assert errs == [], f"Trial {trial} sheet {s.index} errors: {errs}"


def test_d_undo_redo_and_locked_instances(dxf_fixtures):
    job = Job(
        name="UndoTest",
        sheets=[Sheet(index=1, width=600.0, height=400.0, edge_margin=10.0), Sheet(index=2, width=600.0, height=400.0, edge_margin=10.0)],
    )
    add_part_to_job(job, import_dxf(dxf_fixtures["rect_100x50"], part_name="P"), quantity=2)
    assert nest_job(job).success

    iids = list(job.instances.keys())
    iid0 = iids[0]
    orig_tf = job.instances[iid0].transform
    stack = CommandStack()

    # Move + rotate + lock + move sheet
    moved_tf = Transform2D(orig_tf.x + 25.0, orig_tf.y + 15.0, 90.0, False)
    stack.execute(job, TransformInstanceCommand(iid0, moved_tf))
    assert math.isclose(job.instances[iid0].transform.x, orig_tf.x + 25.0)
    assert job.instances[iid0].transform.rotation_deg == 90.0

    stack.execute(job, LockInstanceCommand(iid0, True))
    assert job.instances[iid0].locked is True

    stack.execute(job, MoveInstanceSheetCommand(iid0, job.sheets[1].id))
    assert job.instances[iid0].sheet_id == job.sheets[1].id

    # Undo all three
    stack.undo(job)
    assert job.instances[iid0].sheet_id == job.sheets[0].id
    stack.undo(job)
    assert job.instances[iid0].locked is False
    stack.undo(job)
    assert math.isclose(job.instances[iid0].transform.x, orig_tf.x)

    # Redo move
    stack.redo(job)
    assert math.isclose(job.instances[iid0].transform.x, orig_tf.x + 25.0)


def test_d_worker_process_and_cancellation(dxf_fixtures):
    job = Job(
        name="WorkerCancel",
        sheets=[Sheet(index=1, width=2500.0, height=1250.0, edge_margin=10.0)],
        nesting_settings=NestingSettings(part_gap=5.0, seed=42, time_limit_s=10.0),
    )
    add_part_to_job(job, import_dxf(dxf_fixtures["l_bracket_arcs"], part_name="L"), quantity=25)
    add_part_to_job(job, import_dxf(dxf_fixtures["rect_100x50"], part_name="R"), quantity=25)

    worker = NestingWorker(job)
    worker.start()
    time.sleep(0.15)
    t_cancel = time.perf_counter()
    worker.cancel()
    res, _ = worker.get_result(timeout=5.0)
    cancel_latency = time.perf_counter() - t_cancel
    assert cancel_latency < 2.0, f"Cancellation took {cancel_latency:.2f}s (> 2.0s)"
    # Either cancelled cleanly or finished very fast
    assert res.cancelled or res.success


def test_d_small_fillet_arc_part_no_false_oob_error(tmp_path):
    """Regression: small-radius fillet arcs flush against the edge margin must not trigger false OOB errors."""
    import ezdxf

    dxf_p = tmp_path / "small_fillet_part.dxf"
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    # 43x25 mm part with R=2mm fillet arcs matching real shop gusset geometry
    msp.add_arc((2.525, 2.452), radius=2.0, start_angle=130.366, end_angle=270.0)
    msp.add_line((2.525, 0.452), (43.277, 0.452))
    msp.add_line((43.277, 0.452), (43.277, 23.770))
    msp.add_arc((41.277, 23.770), radius=2.0, start_angle=0.0, end_angle=107.266)
    msp.add_arc((74.057, -81.699), radius=112.446, start_angle=107.266, end_angle=130.366)
    doc.saveas(str(dxf_p))

    job = Job(
        name="SmallFilletJob",
        sheets=[Sheet(index=1, width=2500.0, height=1250.0, edge_margin=10.0)],
        nesting_settings=NestingSettings(part_gap=5.0, sheet_edge_margin=10.0, seed=42, time_limit_s=5.0),
    )
    add_part_to_job(job, import_dxf(dxf_p, part_name="SmallGusset"), quantity=4)
    res = nest_job(job)
    assert res.success is True, res.errors
    assert res.placed_count == 4
    for s in job.sheets:
        assert validate_sheet_placements(job, s) == []


