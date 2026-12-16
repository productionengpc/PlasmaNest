"""Small-feature detection (minimum hole diameter, minimum internal radius, minimum cut spacing). Never alters geometry."""

from __future__ import annotations

from typing import List

from core.geometry import ArcSeg, CircleSeg, primitives_to_polygon
from core.models import (
    ContourRole,
    MachineProfile,
    PartInstance,
    ValidationIssue,
    ValidationSeverity,
)


def check_small_features(inst: PartInstance, profile: MachineProfile) -> List[ValidationIssue]:
    """Flag small holes, tight internal radii, and narrow cut spacing on an instance without altering geometry."""
    issues: List[ValidationIssue] = []

    polys = []
    for c in inst.contours:
        c.small_feature_flags.clear()
        if c.role == ContourRole.INTERNAL and c.closed:
            if len(c.primitives) == 1 and isinstance(c.primitives[0], CircleSeg):
                diam = 2.0 * c.primitives[0].radius
                if diam < profile.min_hole_diameter - 1e-6:
                    msg = f"Hole diameter {diam:.2f} mm < min_hole_diameter ({profile.min_hole_diameter:.2f} mm)."
                    c.small_feature_flags.append(msg)
                    issues.append(
                        ValidationIssue(
                            code="small_hole",
                            severity=ValidationSeverity.WARNING,
                            message=msg,
                            contour_id=c.id,
                            instance_id=inst.id,
                        )
                    )
            else:
                bx0, by0, bx1, by1 = c.bbox()
                min_span = min(bx1 - bx0, by1 - by0)
                if min_span < profile.min_hole_diameter - 1e-6:
                    msg = f"Internal feature span {min_span:.2f} mm < min_hole_diameter ({profile.min_hole_diameter:.2f} mm)."
                    c.small_feature_flags.append(msg)
                    issues.append(
                        ValidationIssue(
                            code="small_hole",
                            severity=ValidationSeverity.WARNING,
                            message=msg,
                            contour_id=c.id,
                            instance_id=inst.id,
                        )
                    )

        # Check arc radii against min_internal_radius
        for prim in c.primitives:
            if isinstance(prim, ArcSeg) and prim.radius < profile.min_internal_radius - 1e-6:
                msg = f"Arc radius {prim.radius:.2f} mm < min_internal_radius ({profile.min_internal_radius:.2f} mm)."
                if msg not in c.small_feature_flags:
                    c.small_feature_flags.append(msg)
                    issues.append(
                        ValidationIssue(
                            code="small_internal_radius",
                            severity=ValidationSeverity.WARNING,
                            message=msg,
                            contour_id=c.id,
                            instance_id=inst.id,
                        )
                    )

        if c.closed:
            poly = primitives_to_polygon(c.primitives, chord_tol=0.05, conservative_outward=False)
            if not poly.is_empty:
                polys.append((c, poly))

    # Minimum cut spacing between distinct contours of the same instance
    for i in range(len(polys)):
        ci, pi = polys[i]
        for j in range(i + 1, len(polys)):
            cj, pj = polys[j]
            dist = pi.exterior.distance(pj.exterior)
            if 1e-4 < dist < profile.min_cut_spacing - 1e-6:
                msg = f"Cut spacing {dist:.2f} mm < min_cut_spacing ({profile.min_cut_spacing:.2f} mm)."
                ci.small_feature_flags.append(msg)
                issues.append(
                    ValidationIssue(
                        code="small_cut_spacing",
                        severity=ValidationSeverity.WARNING,
                        message=msg,
                        contour_id=ci.id,
                        instance_id=inst.id,
                    )
                )

    return issues

