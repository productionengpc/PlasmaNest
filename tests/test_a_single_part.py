"""Stage 1 (Test A): DXF import accuracy, layer naming contract, quantity-to-instances, and broken fixtures."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from core.dxf_io.importer import import_dxf, repair_part
from core.layers import (
    format_instance_layer_name,
    resolve_unique_part_prefixes,
    sanitize_part_name,
)
from core.models import ContourRole, Job
from core.parts import add_part_to_job, update_part_quantity
from tests.fixtures.make_fixtures import make_all_fixtures


@pytest.fixture(scope="module")
def dxf_fixtures(tmp_path_factory) -> dict[str, Path]:
    out_dir = tmp_path_factory.mktemp("dxf_fixtures")
    return make_all_fixtures(out_dir)


def test_a_rect_100x50_import_and_dimensions(dxf_fixtures):
    part = import_dxf(dxf_fixtures["rect_100x50"])
    assert part.validation_status == "valid"
    assert len(part.contours) == 1
    assert part.contours[0].role == ContourRole.EXTERNAL
    assert part.contours[0].closed is True
    assert math.isclose(part.width, 100.0, abs_tol=1e-4)
    assert math.isclose(part.height, 50.0, abs_tol=1e-4)
    assert math.isclose(part.net_area, 5000.0, abs_tol=1.0)
    assert math.isclose(part.perimeter, 300.0, abs_tol=1e-4)
    assert part.unit_source == "mm"
    assert part.unit_was_missing is False


def test_a_rect_with_holes_classification_and_net_area(dxf_fixtures):
    part = import_dxf(dxf_fixtures["rect_with_holes"])
    assert part.validation_status == "valid"
    assert len(part.contours) == 4
    externals = [c for c in part.contours if c.role == ContourRole.EXTERNAL]
    internals = [c for c in part.contours if c.role == ContourRole.INTERNAL]
    assert len(externals) == 1
    assert len(internals) == 3
    expected_holes_area = math.pi * (5.0**2 + 2.0**2 + 1.0**2)
    expected_net = 5000.0 - expected_holes_area
    assert math.isclose(part.net_area, expected_net, rel_tol=1e-2)


def test_a_exact_curves_supported(dxf_fixtures):
    # L-bracket with arcs
    l_part = import_dxf(dxf_fixtures["l_bracket_arcs"])
    assert l_part.validation_status == "valid"
    assert math.isclose(l_part.width, 100.0, abs_tol=1e-3)
    assert math.isclose(l_part.height, 80.0, abs_tol=1e-3)

    # Circle
    c_part = import_dxf(dxf_fixtures["circle_50"])
    assert c_part.validation_status == "valid"
    assert math.isclose(c_part.width, 50.0, abs_tol=1e-3)
    assert math.isclose(c_part.height, 50.0, abs_tol=1e-3)

    # Bulge polyline (100x40 stadium)
    b_part = import_dxf(dxf_fixtures["bulge_polyline"])
    assert b_part.validation_status == "valid"
    assert math.isclose(b_part.width, 100.0, abs_tol=1e-3)
    assert math.isclose(b_part.height, 40.0, abs_tol=1e-3)

    # Spline outline
    s_part = import_dxf(dxf_fixtures["spline_outline"])
    assert len(s_part.contours) >= 1
    assert s_part.width > 50.0
    assert s_part.height > 40.0

    # Block INSERT exploded
    blk_part = import_dxf(dxf_fixtures["block_insert_rect"])
    assert blk_part.validation_status == "valid"
    assert math.isclose(blk_part.width, 80.0, abs_tol=1e-3)
    assert math.isclose(blk_part.height, 40.0, abs_tol=1e-3)


def test_a_quantity_5_yields_5_unique_instances_and_layers(dxf_fixtures):
    job = Job(name="TestJob")
    part = import_dxf(dxf_fixtures["rect_100x50"], part_name="Plate A/1")
    instances = add_part_to_job(job, part, quantity=5)

    assert len(instances) == 5
    ids = [i.id for i in instances]
    assert len(set(ids)) == 5

    layer_names = [job.layers[i.layer_id].name for i in instances]
    assert layer_names == [
        "Plate_A_1_001",
        "Plate_A_1_002",
        "Plate_A_1_003",
        "Plate_A_1_004",
        "Plate_A_1_005",
    ]
    # Reducing quantity deletes extra instances and their layers
    update_part_quantity(job, part.id, 3)
    assert len(job.instances) == 3
    assert len(job.layers) == 3


def test_a_layer_name_sanitization_and_collision_rules():
    assert sanitize_part_name('Part <A>/B:C*D?E|F=G`H "1"') == "Part__A__B_C_D_E_F_G_H__1_"
    prefixes = resolve_unique_part_prefixes({"p1": "Bracket A", "p2": "Bracket/A", "p3": "Bracket:A"})
    assert prefixes == {"p1": "Bracket_A", "p2": "Bracket_A-2", "p3": "Bracket_A-3"}
    assert format_instance_layer_name("PART", 1) == "PART_001"
    assert format_instance_layer_name("PART", 999) == "PART_999"
    assert format_instance_layer_name("PART", 1000) == "PART_1000"


def test_a_broken_fixtures_produce_warnings_not_crashes(dxf_fixtures):
    # Open contour
    p_open = import_dxf(dxf_fixtures["broken_open_contour"])
    assert any(i.code == "open_contour" for i in p_open.validation_issues)

    # Duplicate line
    p_dup = import_dxf(dxf_fixtures["broken_duplicate_line"])
    assert any(i.code == "duplicate_entity" for i in p_dup.validation_issues)

    # Zero-length entity
    p_zero = import_dxf(dxf_fixtures["broken_zero_length"])
    assert any(i.code == "zero_length" for i in p_zero.validation_issues)

    # Unsupported entities reported with counts
    p_unsup = import_dxf(dxf_fixtures["broken_unsupported_entity"])
    unsup_issues = [i for i in p_unsup.validation_issues if i.code == "unsupported_entity"]
    assert len(unsup_issues) == 2
    assert sum(i.count for i in unsup_issues) == 2

    # Missing unit
    p_unit = import_dxf(dxf_fixtures["broken_unit_missing"], fallback_unit="mm")
    assert p_unit.unit_was_missing is True
    assert p_unit.unit_source == "mm"
    assert any(i.code == "unit_missing" for i in p_unit.validation_issues)

    # User-triggered repair closes small gap, logs history, and keeps untouched_contours intact
    p_gap = import_dxf(dxf_fixtures["broken_small_gap"])
    assert any(i.code == "small_gap" for i in p_gap.validation_issues)
    assert p_gap.untouched_contours[0].closed is False
    repair_part(p_gap, ["close_small_gaps"])
    assert p_gap.contours[0].closed is True
    assert p_gap.untouched_contours[0].closed is False  # untouched copy preserved
    assert len(p_gap.repair_history) == 1

