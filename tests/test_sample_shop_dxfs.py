"""Integration test against the user's real shop DXF files in `sample dxf files/`."""

from __future__ import annotations

from pathlib import Path
import math

import ezdxf
import pytest

from core.dxf_io import export_sheet_dxf, import_dxf, verify_exported_sheet
from core.models import GeometryState, Job, MachineProfile, NestingSettings, Sheet
from core.nesting import nest_job, validate_sheet_placements
from core.parts import add_part_to_job
from core.plasma import prepare_job_plasma

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "sample dxf files"


@pytest.mark.skipif(not SAMPLE_DIR.is_dir(), reason="No `sample dxf files` folder present")
def test_real_shop_dxfs_import_nest_plasma_export_and_verify(tmp_path):
    dxfs = sorted(SAMPLE_DIR.glob("*.dxf"))
    assert len(dxfs) > 0

    job = Job(
        name="RealShopBatch",
        sheets=[Sheet(index=1, width=2500.0, height=1250.0, edge_margin=10.0)],
        nesting_settings=NestingSettings(part_gap=5.0, sheet_edge_margin=10.0, seed=42, time_limit_s=12.0),
        machine_profile=MachineProfile(kerf_width=1.5),
    )

    valid_count = 0
    for p in dxfs:
        part = import_dxf(p)
        assert part.width > 0 and part.height > 0
        if part.validation_status == "valid":
            valid_count += 1
        add_part_to_job(job, part, quantity=2)

    assert valid_count >= 11

    res = nest_job(job)
    assert res.success is True, res.errors
    assert res.placed_count == res.required_count == len(dxfs) * 2
    for s in job.sheets:
        assert validate_sheet_placements(job, s) == []

    prepare_job_plasma(job)

    for s in job.sheets:
        if not job.instances_on_sheet(s.id):
            continue
        exp = export_sheet_dxf(job, s, tmp_path, geometry_state=GeometryState.CUTTING)
        ver = verify_exported_sheet(exp.dxf_path, exp.manifest_path)
        assert ver.passed is True, ver.errors

        doc = ezdxf.readfile(str(exp.dxf_path))
        aud = doc.audit()
        assert len(aud.errors) == 0, [e.message for e in aud.errors]
        for ent in doc.modelspace():
            if ent.dxftype() == "ELLIPSE":
                maj = math.hypot(ent.dxf.major_axis.x, ent.dxf.major_axis.y)
                assert maj > 1e-6
                assert 0.0 < ent.dxf.ratio <= 1.0 + 1e-9
                assert (ent.dxf.end_param - ent.dxf.start_param) > 1e-5


@pytest.mark.skipif(not SAMPLE_DIR.is_dir(), reason="No `sample dxf files` folder present")
def test_reversed_full_ellipse_exports_valid_autocad_dxf(tmp_path):
    """Regression test: kerf-disabled reversed full ellipses must export as valid 0..2pi ELLIPSE for AutoCAD."""
    target = SAMPLE_DIR / "ASY_114_LateralBarBattery_B.dxf"
    if not target.is_file():
        pytest.skip("ASY_114_LateralBarBattery_B.dxf not present")
    job = Job(
        name="EllipseAcadCheck",
        sheets=[Sheet(index=1, width=1000.0, height=500.0, edge_margin=10.0)],
        nesting_settings=NestingSettings(part_gap=5.0, time_limit_s=5.0),
        machine_profile=MachineProfile(kerf_enabled=False, kerf_width=1.5),
    )
    add_part_to_job(job, import_dxf(target), quantity=2)
    assert nest_job(job).success
    prepare_job_plasma(job)
    exp = export_sheet_dxf(job, job.sheets[0], tmp_path, geometry_state=GeometryState.CUTTING, join_leads_into_polyline=True)
    doc = ezdxf.readfile(str(exp.dxf_path))
    assert len(doc.audit().errors) == 0
    ellipses = [e for e in doc.modelspace() if e.dxftype() == "ELLIPSE"]
    assert len(ellipses) == 4
    for el in ellipses:
        assert abs(el.dxf.start_param) < 1e-6
        assert abs(el.dxf.end_param - 2.0 * math.pi) < 1e-6
        assert 0.0 < el.dxf.ratio <= 1.0


