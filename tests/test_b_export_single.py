"""Stage 4 (Test B): Single-part DXF export, manifest, NESTAPP XDATA, and verifier pass."""

from __future__ import annotations

from pathlib import Path

import ezdxf
import pytest

from core.dxf_io import NESTAPP_ID, export_sheet_dxf, import_dxf, verify_exported_sheet
from core.models import GeometryState, Job, LeadSettings, LeadStyle, MachineProfile, Sheet
from core.nesting import nest_job
from core.parts import add_part_to_job
from core.plasma import prepare_job_plasma
from tests.fixtures.make_fixtures import make_all_fixtures


@pytest.fixture(scope="module")
def dxf_fixtures(tmp_path_factory) -> dict[str, Path]:
    return make_all_fixtures(tmp_path_factory.mktemp("dxf_stage4_b"))


def test_b_single_part_export_layer_contract_and_verifier(dxf_fixtures, tmp_path):
    profile = MachineProfile(
        kerf_width=1.0,
        lead_in=LeadSettings(enabled=True, style=LeadStyle.ARC, length=2.0, angle_deg=45.0, radius=1.5),
        lead_out=LeadSettings(enabled=True, style=LeadStyle.STRAIGHT, length=1.5, angle_deg=30.0, radius=1.5),
    )
    job = Job(
        name="SingleExportJob",
        sheets=[Sheet(index=1, width=500.0, height=300.0, edge_margin=15.0)],
        machine_profile=profile,
    )
    part = import_dxf(dxf_fixtures["rect_with_holes"], part_name="Flange Plate")
    add_part_to_job(job, part, quantity=1)
    assert nest_job(job).success
    prepare_job_plasma(job)

    exp = export_sheet_dxf(job, job.sheets[0], tmp_path, geometry_state=GeometryState.CUTTING)
    assert exp.dxf_path.exists()
    assert exp.manifest_path.exists()
    assert exp.manifest["drawing_type"] == "cutting_preparation_dxf_not_nc_code"

    ver = verify_exported_sheet(exp.dxf_path, exp.manifest_path)
    assert ver.passed is True, f"Verification failed: {ver.errors}"

    # Inspect reopened DXF directly
    doc = ezdxf.readfile(str(exp.dxf_path))
    assert "Flange_Plate_001" in doc.layers
    inst_entities = [e for e in doc.modelspace() if e.dxf.layer == "Flange_Plate_001"]
    assert len(inst_entities) > 0
    roles = set()
    for e in inst_entities:
        assert e.has_xdata(NESTAPP_ID)
        for code, val in e.get_xdata(NESTAPP_ID):
            if code == 1000 and val.startswith("role="):
                roles.add(val.split("=", 1)[1])
    assert {"profile", "lead_in", "lead_out"}.issubset(roles)

