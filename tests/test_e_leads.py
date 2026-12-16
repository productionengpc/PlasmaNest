"""Stage 3 (Test E): Plasma lead-in/lead-out direction, scrap/slug placement, collision rejection, and flagging."""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from shapely.geometry import Point

from core.dxf_io.importer import import_dxf
from core.geometry import primitives_to_polygon
from core.models import (
    ContourRole,
    Job,
    LeadKind,
    LeadSettings,
    LeadStyle,
    MachineProfile,
    Sheet,
)
from core.nesting import nest_job
from core.parts import add_part_to_job
from core.plasma import prepare_instance_plasma, prepare_job_plasma
from tests.fixtures.make_fixtures import make_all_fixtures


@pytest.fixture(scope="module")
def dxf_fixtures(tmp_path_factory) -> dict[str, Path]:
    return make_all_fixtures(tmp_path_factory.mktemp("dxf_stage3_e"))


def test_e_external_starts_in_scrap_internal_starts_in_slug(dxf_fixtures):
    profile = MachineProfile(
        kerf_width=1.0,
        lead_in=LeadSettings(enabled=True, style=LeadStyle.ARC, length=2.0, angle_deg=45.0, radius=1.5),
        lead_out=LeadSettings(enabled=True, style=LeadStyle.STRAIGHT, length=1.5, angle_deg=30.0, radius=1.5),
    )
    job = Job(
        name="LeadSides",
        sheets=[Sheet(index=1, width=500.0, height=300.0, edge_margin=15.0)],
        machine_profile=profile,
    )
    part = import_dxf(dxf_fixtures["rect_with_holes"], part_name="PlateHoles")
    add_part_to_job(job, part, quantity=1)
    assert nest_job(job).success
    prepare_job_plasma(job)

    inst = next(iter(job.instances.values()))
    contours_by_id = {c.id: c for c in inst.kerf_contours}
    leads_in = [l for l in inst.leads if l.kind == LeadKind.IN]
    assert len(leads_in) >= 2  # External + Ø10 hole at minimum

    for lead in leads_in:
        c = contours_by_id[lead.contour_id]
        poly = primitives_to_polygon(c.primitives, chord_tol=0.05, conservative_outward=False)
        pierce = Point(lead.pierce_point.x, lead.pierce_point.y)
        if c.role == ContourRole.EXTERNAL:
            assert not poly.contains(pierce), "External lead-in pierce must be in scrap (outside contour)"
        else:
            assert poly.contains(pierce), "Internal lead-in pierce must be in slug (inside hole)"


def test_e_no_lead_fits_flags_contour_without_fallback(dxf_fixtures):
    # Huge 15mm lead-in cannot possibly fit inside Ø10, Ø4, or Ø2 holes
    profile = MachineProfile(
        kerf_width=0.5,
        lead_in=LeadSettings(enabled=True, style=LeadStyle.STRAIGHT, length=15.0, angle_deg=45.0, radius=5.0),
        lead_out=LeadSettings(enabled=False),
    )
    job = Job(
        name="NoLeadFit",
        sheets=[Sheet(index=1, width=500.0, height=300.0, edge_margin=25.0)],
        machine_profile=profile,
    )
    part = import_dxf(dxf_fixtures["rect_with_holes"], part_name="TightHoles")
    add_part_to_job(job, part, quantity=1)
    assert nest_job(job).success
    prepare_job_plasma(job)

    inst = next(iter(job.instances.values()))
    internals = [c for c in inst.kerf_contours if c.role == ContourRole.INTERNAL]
    assert len(internals) == 3
    for hole in internals:
        assert hole.flagged_no_lead is True
        assert hole.no_lead_reason != ""
        # Confirm NO lead was arbitrarily emitted for this flagged contour
        assert not any(l.contour_id == hole.id for l in inst.leads)


def test_e_regenerating_one_instance_touches_only_that_instance(dxf_fixtures):
    job = Job(
        name="SingleRegen",
        sheets=[Sheet(index=1, width=600.0, height=400.0, edge_margin=15.0)],
        machine_profile=MachineProfile(kerf_width=1.0),
    )
    add_part_to_job(job, import_dxf(dxf_fixtures["rect_100x50"], part_name="Rect"), quantity=2)
    assert nest_job(job).success
    prepare_job_plasma(job)

    inst0, inst1 = list(job.instances.values())
    inst1_lead_ids_before = [l.id for l in inst1.leads]
    inst0_lead_ids_before = [l.id for l in inst0.leads]

    # Regenerate ONLY inst0
    prepare_instance_plasma(job, inst0.id)

    assert [l.id for l in inst1.leads] == inst1_lead_ids_before
    assert [l.id for l in inst0.leads] != inst0_lead_ids_before


def test_e_laser_mode_skips_leads_and_plasma_mode_generates_leads(dxf_fixtures, tmp_path):
    from core.dxf_io import export_sheet_dxf, verify_exported_sheet
    from core.models import GeometryState

    job = Job(
        name="LaserVsPlasma",
        sheets=[Sheet(index=1, width=600.0, height=400.0, edge_margin=15.0)],
        machine_profile=MachineProfile(cutting_process="laser", kerf_width=0.2),
    )
    add_part_to_job(job, import_dxf(dxf_fixtures["rect_with_holes"], part_name="LaserPlate"), quantity=1)
    assert nest_job(job).success
    prepare_job_plasma(job)

    inst = next(iter(job.instances.values()))
    assert len(inst.leads) == 0
    assert all(not c.flagged_no_lead for c in inst.kerf_contours)

    exp_laser = export_sheet_dxf(job, job.sheets[0], tmp_path, geometry_state=GeometryState.CUTTING, join_leads_into_polyline=True)
    ver_laser = verify_exported_sheet(exp_laser.dxf_path, exp_laser.manifest_path)
    assert ver_laser.passed is True, ver_laser.errors

    # Switch to Plasma -> leads are generated automatically
    job.machine_profile.cutting_process = "plasma"
    job.machine_profile.lead_in.enabled = True
    job.machine_profile.lead_out.enabled = True
    prepare_job_plasma(job)
    assert len(inst.leads) > 0
    assert any(l.kind == LeadKind.IN for l in inst.leads)
    assert any(l.kind == LeadKind.OUT for l in inst.leads)

    # Switch back to Laser -> leads removed immediately
    job.machine_profile.cutting_process = "laser"
    prepare_job_plasma(job)
    assert len(inst.leads) == 0


