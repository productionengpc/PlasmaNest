"""Stage 4 (Test G): Layer operations by UUID and export verifier failure on deliberately corrupted DXFs."""

from __future__ import annotations

from pathlib import Path

import ezdxf
import pytest

from core.dxf_io import NESTAPP_ID, export_sheet_dxf, import_dxf, verify_exported_sheet
from core.geometry import Transform2D
from core.layers import (
    delete_instance,
    rename_instance_layer,
    set_instance_color,
    set_instance_locked,
    set_instance_visibility,
)
from core.models import GeometryState, Job, MachineProfile, Sheet
from core.nesting import nest_job
from core.parts import add_part_to_job, apply_instance_transform
from core.plasma import prepare_job_plasma
from tests.fixtures.make_fixtures import make_all_fixtures


@pytest.fixture(scope="module")
def dxf_fixtures(tmp_path_factory) -> dict[str, Path]:
    return make_all_fixtures(tmp_path_factory.mktemp("dxf_stage4_g"))


def _make_prepared_two_instance_job(dxf_fixtures) -> Job:
    job = Job(
        name="LayerOpsJob",
        sheets=[Sheet(index=1, width=600.0, height=400.0, edge_margin=15.0)],
        machine_profile=MachineProfile(kerf_width=1.0),
    )
    add_part_to_job(job, import_dxf(dxf_fixtures["rect_100x50"], part_name="Widget"), quantity=2)
    assert nest_job(job).success
    prepare_job_plasma(job)
    return job


def test_g_layer_operations_act_on_whole_instance_by_id(dxf_fixtures, tmp_path):
    job = _make_prepared_two_instance_job(dxf_fixtures)
    inst0, inst1 = list(job.instances.values())

    # Rename layer changes name, NOT instance UUID
    orig_id = inst0.id
    new_name = rename_instance_layer(job, inst0.id, "Custom_Part_Alpha")
    assert new_name == "Custom_Part_Alpha"
    assert inst0.id == orig_id

    # Visibility, lock, color
    set_instance_visibility(job, inst0.id, False)
    set_instance_locked(job, inst0.id, True)
    set_instance_color(job, inst0.id, (255, 50, 50))

    # Move transforms profile and leads together
    old_pierce = inst1.leads[0].pierce_point
    old_tf = inst1.transform
    apply_instance_transform(job, inst1.id, Transform2D(old_tf.x + 20.0, old_tf.y + 10.0, old_tf.rotation_deg, False))
    assert abs(inst1.leads[0].pierce_point.x - (old_pierce.x + 20.0)) < 1e-6
    assert abs(inst1.leads[0].pierce_point.y - (old_pierce.y + 10.0)) < 1e-6

    exp = export_sheet_dxf(job, job.sheets[0], tmp_path, geometry_state=GeometryState.CUTTING)
    ver = verify_exported_sheet(exp.dxf_path, exp.manifest_path)
    assert ver.passed is True, ver.errors

    # Verify layer flags persisted into DXF
    doc = ezdxf.readfile(str(exp.dxf_path))
    l0 = doc.layers.get("Custom_Part_Alpha")
    assert l0.is_off()
    assert l0.is_locked()

    # Delete inst0 removes its layer and all linked entities
    delete_instance(job, inst0.id)
    assert inst0.id not in job.instances
    assert inst0.layer_id not in job.layers


def test_g_verifier_fails_on_corrupted_exports(dxf_fixtures, tmp_path):
    job = _make_prepared_two_instance_job(dxf_fixtures)
    exp = export_sheet_dxf(job, job.sheets[0], tmp_path, geometry_state=GeometryState.CUTTING)
    assert verify_exported_sheet(exp.dxf_path, exp.manifest_path).passed is True

    # Corruption 1: Move a lead_in entity onto global layer "_RAPIDS"
    c1 = tmp_path / "corrupt_global_lead.dxf"
    doc1 = ezdxf.readfile(str(exp.dxf_path))
    for ent in doc1.modelspace():
        if ent.has_xdata(NESTAPP_ID) and any(v == "role=lead_in" for _, v in ent.get_xdata(NESTAPP_ID)):
            ent.dxf.layer = "_RAPIDS"
            break
    doc1.saveas(str(c1))
    v1 = verify_exported_sheet(c1, exp.manifest_path)
    assert v1.passed is False
    assert any("global layer" in e.lower() or "count mismatch" in e.lower() for e in v1.errors)

    # Corruption 2: Move a profile entity to the OTHER instance's layer
    c2 = tmp_path / "corrupt_wrong_layer.dxf"
    doc2 = ezdxf.readfile(str(exp.dxf_path))
    layers = [item["layer"] for item in exp.manifest["instances"]]
    for ent in doc2.modelspace():
        if ent.dxf.layer == layers[0]:
            ent.dxf.layer = layers[1]
            break
    doc2.saveas(str(c2))
    v2 = verify_exported_sheet(c2, exp.manifest_path)
    assert v2.passed is False

    # Corruption 3: Shift a profile entity by 0.05 mm (> 0.001 mm bbox tolerance)
    c3 = tmp_path / "corrupt_bbox_shift.dxf"
    doc3 = ezdxf.readfile(str(exp.dxf_path))
    for ent in doc3.modelspace():
        if ent.dxftype() in ("LINE", "LWPOLYLINE") and ent.dxf.layer == layers[0] and ent.has_xdata(NESTAPP_ID):
            if any(v == "role=profile" for _, v in ent.get_xdata(NESTAPP_ID)):
                ent.translate(0.05, 0.0, 0.0)
    doc3.saveas(str(c3))
    v3 = verify_exported_sheet(c3, exp.manifest_path)
    assert v3.passed is False
    assert any("bbox" in e.lower() for e in v3.errors)

    # Corruption 4: Duplicate a profile entity
    c4 = tmp_path / "corrupt_duplicate.dxf"
    doc4 = ezdxf.readfile(str(exp.dxf_path))
    for ent in list(doc4.modelspace()):
        if ent.dxftype() in ("LINE", "LWPOLYLINE") and ent.dxf.layer == layers[0] and ent.has_xdata(NESTAPP_ID):
            if any(v == "role=profile" for _, v in ent.get_xdata(NESTAPP_ID)):
                if ent.dxftype() == "LINE":
                    dup = doc4.modelspace().add_line(ent.dxf.start, ent.dxf.end, dxfattribs={"layer": layers[0]})
                else:
                    dup = doc4.modelspace().add_lwpolyline(list(ent.get_points("xyb")), format="xyb", close=ent.closed, dxfattribs={"layer": layers[0]})
                dup.set_xdata(NESTAPP_ID, list(ent.get_xdata(NESTAPP_ID)))
                break
    doc4.saveas(str(c4))
    v4 = verify_exported_sheet(c4, exp.manifest_path)
    assert v4.passed is False
    assert any("duplicate" in e.lower() or "count mismatch" in e.lower() for e in v4.errors)


def test_solidworks_caret_and_comma_layer_names_sanitized_for_autocad(dxf_fixtures, tmp_path):
    """Regression test: SolidWorks '^' and ',' in part names must be sanitized so AutoCAD accepts LAYER table."""
    job = Job(
        name="SolidWorksJob",
        sheets=[Sheet(index=1, width=600.0, height=400.0, edge_margin=15.0)],
        machine_profile=MachineProfile(kerf_width=1.0),
    )
    add_part_to_job(
        job,
        import_dxf(dxf_fixtures["rect_100x50"], part_name="3mm_P1_CH_701_011^P1_CH_701,FrontFrame"),
        quantity=1,
    )
    assert nest_job(job).success
    prepare_job_plasma(job)

    # Also simulate a legacy saved job that already had '^' in layer.name
    inst = next(iter(job.instances.values()))
    job.layers[inst.layer_id].name = "3mm_P1_CH_701_011^P1_CH_701_FrontFrame_001"

    exp = export_sheet_dxf(job, job.sheets[0], tmp_path, geometry_state=GeometryState.CUTTING)
    ver = verify_exported_sheet(exp.dxf_path, exp.manifest_path)
    assert ver.passed is True, ver.errors

    doc = ezdxf.readfile(str(exp.dxf_path))
    assert doc.header.get("$EXTNAMES") == 1
    for l in doc.layers:
        assert "^" not in l.dxf.name
        assert "," not in l.dxf.name


