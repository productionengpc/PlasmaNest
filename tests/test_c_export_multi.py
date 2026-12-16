"""Stage 4 (Test C): Multi-part, multi-sheet export with globally unique instance layer names."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.dxf_io import export_sheet_dxf, import_dxf, verify_exported_sheet
from core.models import GeometryState, Job, MachineProfile, NestingSettings, Sheet
from core.nesting import nest_job
from core.parts import add_part_to_job
from core.plasma import prepare_job_plasma
from tests.fixtures.make_fixtures import make_all_fixtures


@pytest.fixture(scope="module")
def dxf_fixtures(tmp_path_factory) -> dict[str, Path]:
    return make_all_fixtures(tmp_path_factory.mktemp("dxf_stage4_c"))


def test_c_multi_part_multi_sheet_export_and_verifier(dxf_fixtures, tmp_path):
    job = Job(
        name="MultiSheetExport",
        sheets=[Sheet(index=1, width=320.0, height=220.0, edge_margin=15.0)],
        nesting_settings=NestingSettings(part_gap=8.0, sheet_edge_margin=15.0, seed=42, time_limit_s=3.0),
        machine_profile=MachineProfile(kerf_width=1.0),
    )
    add_part_to_job(job, import_dxf(dxf_fixtures["rect_100x50"], part_name="Plate A"), quantity=6)
    add_part_to_job(job, import_dxf(dxf_fixtures["l_bracket_arcs"], part_name="Plate/A"), quantity=4)  # collides -> Plate_A-2
    add_part_to_job(job, import_dxf(dxf_fixtures["circle_50"], part_name="Disc"), quantity=4)

    res = nest_job(job)
    assert res.success and res.sheets_used >= 2
    prepare_job_plasma(job)

    all_layers_across_sheets = []
    for sheet in job.sheets:
        exp = export_sheet_dxf(job, sheet, tmp_path, geometry_state=GeometryState.CUTTING)
        ver = verify_exported_sheet(exp.dxf_path, exp.manifest_path)
        assert ver.passed is True, f"Sheet {sheet.index} verification failed: {ver.errors}"
        for item in exp.manifest["instances"]:
            all_layers_across_sheets.append(item["layer"])

    # Every instance across ALL sheets has a globally unique layer name
    assert len(all_layers_across_sheets) == 14
    assert len(set(all_layers_across_sheets)) == 14
    assert any(l.startswith("Plate_A_") for l in all_layers_across_sheets)
    assert any(l.startswith("Plate_A-2_") for l in all_layers_across_sheets)

