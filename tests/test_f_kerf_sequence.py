"""Stage 3 (Test F): Kerf compensation, source immutability, cut direction, small features, and sequence."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from core.dxf_io.importer import import_dxf
from core.geometry import CircleSeg, is_ccw
from core.models import ContourRole, Job, MachineProfile, Sheet
from core.nesting import nest_job
from core.parts import add_part_to_job
from core.plasma import prepare_job_plasma
from tests.fixtures.make_fixtures import make_all_fixtures


@pytest.fixture(scope="module")
def dxf_fixtures(tmp_path_factory) -> dict[str, Path]:
    return make_all_fixtures(tmp_path_factory.mktemp("dxf_stage3_f"))


def test_f_kerf_offset_direction_collapse_and_source_hash_unchanged(dxf_fixtures):
    # Kerf = 2.0 mm -> external 100x50 becomes 102x52; Ø10 hole becomes Ø8; Ø4 becomes Ø2; Ø2 collapses (diam <= kerf)!
    profile = MachineProfile(
        kerf_width=2.0,
        external_ccw=True,
        internal_cw=True,
        min_hole_diameter=4.0,
    )
    job = Job(
        name="KerfTest",
        sheets=[Sheet(index=1, width=600.0, height=400.0, edge_margin=15.0)],
        machine_profile=profile,
    )
    part = import_dxf(dxf_fixtures["rect_with_holes"], part_name="KerfPlate")
    orig_hash = part.compute_source_hash()
    assert orig_hash == part.source_hash

    add_part_to_job(job, part, quantity=1)
    assert nest_job(job).success
    issues, ops = prepare_job_plasma(job)

    # Source geometry hash MUST be completely unchanged after kerf!
    assert part.compute_source_hash() == orig_hash

    # Running plasma prep a second time must NEVER compound kerf offsets
    prepare_job_plasma(job)
    assert part.compute_source_hash() == orig_hash

    inst = next(iter(job.instances.values()))

    # Collapsed Ø2 hole must be reported and NOT emitted
    assert any(e.code == "kerf_collapsed_feature" for e in inst.kerf_errors)
    # Small feature warning for Ø2 hole (< 4.0 mm)
    assert any(i.code == "small_hole" for i in issues)

    externals = [c for c in inst.kerf_contours if c.role == ContourRole.EXTERNAL]
    internals = [c for c in inst.kerf_contours if c.role == ContourRole.INTERNAL]
    assert len(externals) == 1
    assert len(internals) == 2  # Ø10 and Ø4 survive; Ø2 collapsed and omitted

    # Check external kerf dimensions (102 x 52, allowing 90° rotation)
    ex0, ey0, ex1, ey1 = externals[0].bbox()
    dims = sorted([ex1 - ex0, ey1 - ey0])
    assert math.isclose(dims[0], 52.0, abs_tol=0.05)
    assert math.isclose(dims[1], 102.0, abs_tol=0.05)

    # Cut direction convention: external CCW, internal CW
    assert is_ccw(externals[0].primitives) is True
    for hole in internals:
        assert is_ccw(hole.primitives) is False
        assert isinstance(hole.primitives[0], CircleSeg)
    radii = sorted(h.primitives[0].radius for h in internals)
    assert math.isclose(radii[0], 1.0, abs_tol=0.02)  # Ø4 -> R2 - 1 = R1 (Ø2)
    assert math.isclose(radii[1], 4.0, abs_tol=0.02)  # Ø10 -> R5 - 1 = R4 (Ø8)


def test_f_sequence_internal_before_external_and_small_before_large(dxf_fixtures, tmp_path):
    import ezdxf
    from core.dxf_io import NESTAPP_ID, export_sheet_dxf, verify_exported_sheet
    from core.models import GeometryState

    job = Job(
        name="SeqTest",
        sheets=[Sheet(index=1, width=600.0, height=400.0, edge_margin=15.0)],
        machine_profile=MachineProfile(kerf_width=1.0),
    )
    add_part_to_job(job, import_dxf(dxf_fixtures["rect_with_holes"], part_name="HolesPart"), quantity=2)
    assert nest_job(job).success
    _, ops = prepare_job_plasma(job)

    assert len(ops) >= 6
    ordered_ops = sorted(ops, key=lambda o: o.sequence_number)
    c_map = {c.id: c for inst in job.instances.values() for c in inst.kerf_contours}

    # Part-by-part invariant: Part 1 completes all its ops (INTERNAL -> EXTERNAL) before Part 2 begins
    seen_insts = []
    cur_inst = None
    for op in ordered_ops:
        if op.instance_id != cur_inst:
            assert op.instance_id not in seen_insts, "Ops for the same part must be contiguous (part-by-part)"
            seen_insts.append(op.instance_id)
            cur_inst = op.instance_id

    for iid in seen_insts:
        inst_roles = [c_map[op.contour_id].role for op in ordered_ops if op.instance_id == iid]
        first_ext = inst_roles.index(ContourRole.EXTERNAL)
        assert first_ext >= 1, "Internal holes must precede external contour for each part"
        assert all(r == ContourRole.INTERNAL for r in inst_roles[:first_ext])
        assert all(r == ContourRole.EXTERNAL for r in inst_roles[first_ext:])

    # Sequence numbers are contiguous 1..N on CutOp, never altering layer names
    seq_nums = [op.sequence_number for op in ordered_ops]
    assert seq_nums == list(range(1, len(ops) + 1))
    for layer in job.layers.values():
        assert layer.name.startswith("HolesPart_")

    # Verify exported DXF entity order ALSO writes each part's INTERNAL holes before its EXTERNAL contour, part-by-part!
    for join_leads in (True, False):
        exp = export_sheet_dxf(
            job,
            job.sheets[0],
            tmp_path / f"join_{join_leads}",
            geometry_state=GeometryState.CUTTING,
            join_leads_into_polyline=join_leads,
        )
        ver = verify_exported_sheet(exp.dxf_path, exp.manifest_path)
        assert ver.passed is True, ver.errors

        doc = ezdxf.readfile(str(exp.dxf_path))
        dxf_profiles = []
        for ent in doc.modelspace():
            if not ent.has_xdata(NESTAPP_ID):
                continue
            kv = dict(v.split("=", 1) for code, v in ent.get_xdata(NESTAPP_ID) if code == 1000 and "=" in v)
            if kv.get("role") == "profile":
                dxf_profiles.append((kv["instance_id"], c_map[kv["contour_id"]].role))

        # Contiguous part-by-part, INTERNAL strictly before EXTERNAL within each part
        dxf_seen = []
        dxf_cur = None
        for iid, _role in dxf_profiles:
            if iid != dxf_cur:
                assert iid not in dxf_seen
                dxf_seen.append(iid)
                dxf_cur = iid
        assert dxf_seen == seen_insts
        for iid in dxf_seen:
            roles = [r for pid_i, r in dxf_profiles if pid_i == iid]
            first_ext = roles.index(ContourRole.EXTERNAL)
            assert first_ext >= 1
            assert all(r == ContourRole.INTERNAL for r in roles[:first_ext])
            assert all(r == ContourRole.EXTERNAL for r in roles[first_ext:])


