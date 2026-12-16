"""Kerf compensation derived strictly from source geometry, with collapse & self-intersection validation."""

from __future__ import annotations

from typing import List, Tuple

import pyclipper
from shapely.geometry import Polygon

from core.geometry import (
    CircleSeg,
    LineSeg,
    Point2D,
    Primitive,
    Transform2D,
    ensure_orientation,
    sample_primitives,
)
from core.models import (
    Contour,
    ContourRole,
    MachineProfile,
    PartInstance,
    SourcePart,
    ValidationIssue,
    ValidationSeverity,
)

CLIPPER_SCALE = 10_000.0  # 0.0001 mm precision


def _determine_offset_delta(contour: Contour, kerf_width: float) -> float:
    """Positive = outward, Negative = inward toward hole centre."""
    half_k = float(kerf_width) * 0.5
    if half_k <= 1e-9:
        return 0.0
    override = contour.kerf_side_override
    if override == "none":
        return 0.0
    if override == "left":
        return half_k
    if override == "right":
        return -half_k
    # Default auto: external outward (+half_k), internal inward (-half_k)
    return half_k if contour.role == ContourRole.EXTERNAL else -half_k


def compute_kerf_contours_for_instance(
    part: SourcePart,
    inst: PartInstance,
    profile: MachineProfile,
    chord_tol: float = 0.05,
) -> Tuple[List[Contour], List[ValidationIssue]]:
    """Derive kerf-compensated contours strictly from `part.contours` (source) + `inst.transform`.

    Never reads from an already-compensated path and never mutates `part.contours`.
    """
    kerf_contours: List[Contour] = []
    errors: List[ValidationIssue] = []

    # Map existing instance contour IDs & overrides by source_contour_id so UUIDs stay stable
    inst_by_src = {c.source_contour_id: c for c in inst.contours if c.source_contour_id}

    for src_c in part.contours:
        existing_c = inst_by_src.get(src_c.id)
        cid = existing_c.id if existing_c else src_c.id
        override = existing_c.kerf_side_override if existing_c else src_c.kerf_side_override

        # Place exact source contour via rigid transform
        placed = src_c.transformed(inst.transform, new_instance_id=inst.id, preserve_id=False)
        placed.id = cid
        placed.source_contour_id = src_c.id
        placed.kerf_side_override = override
        if existing_c:
            placed.lead_in_override = existing_c.lead_in_override
            placed.lead_out_override = existing_c.lead_out_override
            placed.functional_edge_indices = list(existing_c.functional_edge_indices)

        want_ccw = profile.external_ccw if placed.role == ContourRole.EXTERNAL else (not profile.internal_cw)
        eff_kerf = profile.kerf_width if profile.kerf_enabled else 0.0
        delta = _determine_offset_delta(placed, eff_kerf)

        if not placed.closed:
            if abs(delta) > 1e-9:
                errors.append(
                    ValidationIssue(
                        code="kerf_open_contour",
                        severity=ValidationSeverity.WARNING,
                        message=f"Open contour {placed.id} kept without kerf offset.",
                        contour_id=placed.id,
                        instance_id=inst.id,
                    )
                )
            kerf_contours.append(placed)
            continue

        # Zero kerf, kerf disabled, or "none" override: emit exact oriented placed contour
        if abs(delta) <= 1e-9:
            placed.primitives = ensure_orientation(placed.primitives, ccw=want_ccw)
            kerf_contours.append(placed)
            continue

        # Exact analytical offset for single-circle contours
        if len(placed.primitives) == 1 and isinstance(placed.primitives[0], CircleSeg):
            circ = placed.primitives[0]
            new_r = circ.radius + delta
            if new_r <= 1e-4:
                errors.append(
                    ValidationIssue(
                        code="kerf_collapsed_feature",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            f"Collapsed hole/feature on instance {inst.id}, contour {placed.id}: "
                            f"diameter {2*circ.radius:.2f} mm <= kerf {profile.kerf_width:.2f} mm."
                        ),
                        contour_id=placed.id,
                        instance_id=inst.id,
                    )
                )
                continue
            new_circ = CircleSeg(center=circ.center, radius=new_r, ccw=want_ccw)
            out_c = Contour(
                id=placed.id,
                instance_id=inst.id,
                source_contour_id=src_c.id,
                role=placed.role,
                primitives=[new_circ],
                closed=True,
                containment_depth=placed.containment_depth,
                functional_edge_indices=list(placed.functional_edge_indices),
                kerf_side_override=placed.kerf_side_override,
                lead_in_override=placed.lead_in_override,
                lead_out_override=placed.lead_out_override,
            )
            kerf_contours.append(out_c)
            continue

        # General polygon offset via pyclipper
        pts = sample_primitives(placed.primitives, chord_tol=chord_tol)
        if len(pts) < 3:
            errors.append(
                ValidationIssue(
                    code="kerf_invalid_offset",
                    severity=ValidationSeverity.ERROR,
                    message=f"Degenerate contour {placed.id} cannot be offset.",
                    contour_id=placed.id,
                    instance_id=inst.id,
                )
            )
            continue

        # Ensure CCW ring for pyclipper positive=outward, negative=inward convention
        ring = [(int(round(p.x * CLIPPER_SCALE)), int(round(p.y * CLIPPER_SCALE))) for p in pts]
        if len(ring) >= 2 and ring[0] == ring[-1]:
            ring.pop()
        if not pyclipper.Orientation(ring):
            ring.reverse()

        pco = pyclipper.PyclipperOffset()
        pco.AddPath(ring, pyclipper.JT_MITER, pyclipper.ET_CLOSEDPOLYGON)
        sol = pco.Execute(delta * CLIPPER_SCALE)

        if not sol:
            errors.append(
                ValidationIssue(
                    code="kerf_collapsed_feature",
                    severity=ValidationSeverity.ERROR,
                    message=f"Contour {placed.id} collapsed under kerf offset ({delta:+.3f} mm).",
                    contour_id=placed.id,
                    instance_id=inst.id,
                )
            )
            continue

        if len(sol) > 1:
            # For outward offset (delta > 0), narrow exterior relief notches can pinch off a tiny
            # negative-orientation cavity while leaving one valid positive-orientation outer boundary.
            if delta > 0:
                outer_loops = [s for s in sol if pyclipper.Orientation(s)]
                if len(outer_loops) == 1:
                    sol = outer_loops
                    errors.append(
                        ValidationIssue(
                            code="kerf_notch_pinched",
                            severity=ValidationSeverity.WARNING,
                            message=(
                                f"Narrow exterior notch on contour {placed.id} was bridged by kerf "
                                f"({profile.kerf_width:.2f} mm); outer profile preserved."
                            ),
                            contour_id=placed.id,
                            instance_id=inst.id,
                        )
                    )
                else:
                    errors.append(
                        ValidationIssue(
                            code="kerf_invalid_offset",
                            severity=ValidationSeverity.ERROR,
                            message=f"Kerf offset split contour {placed.id} into {len(outer_loops)} loops (self-intersection/pinch-off).",
                            contour_id=placed.id,
                            instance_id=inst.id,
                        )
                    )
                    continue
            else:
                errors.append(
                    ValidationIssue(
                        code="kerf_invalid_offset",
                        severity=ValidationSeverity.ERROR,
                        message=f"Kerf offset split contour {placed.id} into {len(sol)} loops (self-intersection/pinch-off).",
                        contour_id=placed.id,
                        instance_id=inst.id,
                    )
                )
                continue

        offset_coords = [(pt[0] / CLIPPER_SCALE, pt[1] / CLIPPER_SCALE) for pt in sol[0]]
        poly = Polygon(offset_coords)
        if not poly.is_valid or poly.is_empty or poly.area < 1e-4:
            errors.append(
                ValidationIssue(
                    code="kerf_invalid_offset",
                    severity=ValidationSeverity.ERROR,
                    message=f"Kerf offset produced invalid/self-intersecting geometry on contour {placed.id}.",
                    contour_id=placed.id,
                    instance_id=inst.id,
                )
            )
            continue

        # Build LineSeg loop and enforce cut direction
        segs: List[Primitive] = []
        n = len(offset_coords)
        for i in range(n):
            p1 = Point2D(*offset_coords[i])
            p2 = Point2D(*offset_coords[(i + 1) % n])
            if p1.distance_to(p2) > 1e-6:
                segs.append(LineSeg(p1, p2))
        segs = ensure_orientation(segs, ccw=want_ccw)

        kerf_contours.append(
            Contour(
                id=placed.id,
                instance_id=inst.id,
                source_contour_id=src_c.id,
                role=placed.role,
                primitives=segs,
                closed=True,
                containment_depth=placed.containment_depth,
                functional_edge_indices=list(placed.functional_edge_indices),
                kerf_side_override=placed.kerf_side_override,
                lead_in_override=placed.lead_in_override,
                lead_out_override=placed.lead_out_override,
            )
        )

    return kerf_contours, errors
