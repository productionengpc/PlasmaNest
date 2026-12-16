"""DXF importer with block explosion, unit conversion, contour chaining, validation, and explicit repairs."""

from __future__ import annotations

import copy
import datetime
import math
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import ezdxf
from shapely.geometry import LineString, Point, Polygon

from core.geometry import (
    ArcSeg,
    CircleSeg,
    EllipseSeg,
    LineSeg,
    Point2D,
    Primitive,
    SplineSeg,
    bulge_to_arc,
    primitives_bbox,
    primitives_to_polygon,
    sample_primitives,
    signed_area,
)
from core.models import (
    Contour,
    ContourRole,
    RepairRecord,
    SourcePart,
    ValidationIssue,
    ValidationSeverity,
    new_id,
)

# DXF $INSUNITS code -> (unit_name, scale_to_mm)
INSUNITS_MAP: Dict[int, Tuple[str, float]] = {
    1: ("in", 25.4),
    2: ("ft", 304.8),
    4: ("mm", 1.0),
    5: ("cm", 10.0),
    6: ("m", 1000.0),
    8: ("uin", 25.4e-6),
    9: ("mil", 0.0254),
    10: ("yd", 914.4),
    14: ("dm", 100.0),
}

UNIT_TO_MM: Dict[str, float] = {
    "mm": 1.0,
    "cm": 10.0,
    "m": 1000.0,
    "in": 25.4,
    "ft": 304.8,
}

SUPPORTED_TYPES = {"LINE", "ARC", "CIRCLE", "LWPOLYLINE", "POLYLINE", "SPLINE", "ELLIPSE", "INSERT"}


def _is_nonzero_z(z: float, tol: float = 1e-6) -> bool:
    return abs(float(z)) > tol


def _extract_entities(
    entities,
    scale: float,
    primitives: List[Primitive],
    unsupported: Counter,
    nonzero_z_count: List[int],
    zero_length_count: List[int],
) -> None:
    """Recursively extract exact 2D primitives, exploding INSERT blocks."""
    for ent in entities:
        etype = ent.dxftype()
        if etype == "INSERT":
            try:
                virtuals = list(ent.virtual_entities())
                _extract_entities(virtuals, scale, primitives, unsupported, nonzero_z_count, zero_length_count)
            except Exception:
                unsupported["INSERT_ERROR"] += 1
            continue

        if etype == "LINE":
            s = ent.dxf.start
            e = ent.dxf.end
            if _is_nonzero_z(s.z) or _is_nonzero_z(e.z):
                nonzero_z_count[0] += 1
            p1 = Point2D(s.x * scale, s.y * scale)
            p2 = Point2D(e.x * scale, e.y * scale)
            seg = LineSeg(p1, p2)
            if seg.length < 1e-6:
                zero_length_count[0] += 1
            primitives.append(seg)

        elif etype == "ARC":
            c = ent.dxf.center
            if _is_nonzero_z(c.z):
                nonzero_z_count[0] += 1
            r = float(ent.dxf.radius) * scale
            sa = float(ent.dxf.start_angle) % 360.0
            ea = float(ent.dxf.end_angle) % 360.0
            seg = ArcSeg(Point2D(c.x * scale, c.y * scale), r, sa, ea, ccw=True)
            if r < 1e-6 or seg.length < 1e-6:
                zero_length_count[0] += 1
            primitives.append(seg)

        elif etype == "CIRCLE":
            c = ent.dxf.center
            if _is_nonzero_z(c.z):
                nonzero_z_count[0] += 1
            r = float(ent.dxf.radius) * scale
            seg = CircleSeg(Point2D(c.x * scale, c.y * scale), r, ccw=True)
            if r < 1e-6:
                zero_length_count[0] += 1
            primitives.append(seg)

        elif etype == "LWPOLYLINE":
            elev = getattr(ent.dxf, "elevation", 0.0)
            if _is_nonzero_z(elev):
                nonzero_z_count[0] += 1
            pts = list(ent.get_points("xyb"))
            if len(pts) < 2:
                zero_length_count[0] += 1
                continue
            closed = bool(ent.closed)
            count = len(pts) if closed else len(pts) - 1
            for i in range(count):
                x1, y1, bulge = pts[i]
                x2, y2, _ = pts[(i + 1) % len(pts)]
                p1 = Point2D(x1 * scale, y1 * scale)
                p2 = Point2D(x2 * scale, y2 * scale)
                seg = bulge_to_arc(p1, p2, bulge)
                if seg.length < 1e-6:
                    zero_length_count[0] += 1
                primitives.append(seg)

        elif etype == "POLYLINE":
            if ent.is_3d_polyline or ent.is_polygon_mesh or ent.is_poly_face_mesh:
                unsupported[f"POLYLINE_3D"] += 1
                continue
            verts = list(ent.vertices)
            if len(verts) < 2:
                zero_length_count[0] += 1
                continue
            closed = bool(ent.is_closed)
            count = len(verts) if closed else len(verts) - 1
            for i in range(count):
                v1 = verts[i]
                v2 = verts[(i + 1) % len(verts)]
                if _is_nonzero_z(v1.dxf.location.z) or _is_nonzero_z(v2.dxf.location.z):
                    nonzero_z_count[0] += 1
                p1 = Point2D(v1.dxf.location.x * scale, v1.dxf.location.y * scale)
                p2 = Point2D(v2.dxf.location.x * scale, v2.dxf.location.y * scale)
                bulge = float(getattr(v1.dxf, "bulge", 0.0))
                seg = bulge_to_arc(p1, p2, bulge)
                if seg.length < 1e-6:
                    zero_length_count[0] += 1
                primitives.append(seg)

        elif etype == "ELLIPSE":
            c = ent.dxf.center
            ma = ent.dxf.major_axis
            if _is_nonzero_z(c.z) or _is_nonzero_z(ma.z):
                nonzero_z_count[0] += 1
            seg = EllipseSeg(
                center=Point2D(c.x * scale, c.y * scale),
                major_axis=Point2D(ma.x * scale, ma.y * scale),
                ratio=float(ent.dxf.ratio),
                start_param=float(ent.dxf.start_param),
                end_param=float(ent.dxf.end_param),
                ccw=True,
            )
            if seg.length < 1e-6:
                zero_length_count[0] += 1
            primitives.append(seg)

        elif etype == "SPLINE":
            try:
                bspline = ent.construction_tool()
                cps = []
                for cp in bspline.control_points:
                    if len(cp) > 2 and _is_nonzero_z(cp[2]):
                        nonzero_z_count[0] += 1
                    cps.append(Point2D(float(cp[0]) * scale, float(cp[1]) * scale))
                knots = tuple(float(k) for k in bspline.knots())
                weights = tuple(float(w) for w in bspline.weights()) if bspline.is_rational else ()
                seg = SplineSeg(
                    degree=int(bspline.degree),
                    control_points=tuple(cps),
                    knots=knots,
                    weights=weights,
                )
                if seg.length < 1e-6:
                    zero_length_count[0] += 1
                primitives.append(seg)
            except Exception:
                unsupported["SPLINE_INVALID"] += 1

        else:
            unsupported[etype] += 1


def _primitive_signature(p: Primitive, ndigits: int = 3) -> Tuple:
    """Order-independent geometric key for duplicate detection."""
    if isinstance(p, LineSeg):
        a = (round(p.start.x, ndigits), round(p.start.y, ndigits))
        b = (round(p.end.x, ndigits), round(p.end.y, ndigits))
        return ("line", min(a, b), max(a, b))
    if isinstance(p, CircleSeg):
        return ("circle", round(p.center.x, ndigits), round(p.center.y, ndigits), round(p.radius, ndigits))
    if isinstance(p, ArcSeg):
        s = p.start_point()
        e = p.end_point()
        pts_m = p.sample_points(chord_tol=max(p.radius * 0.25, 0.1))
        mid = pts_m[len(pts_m) // 2] if pts_m else s
        a = (round(s.x, ndigits), round(s.y, ndigits))
        b = (round(e.x, ndigits), round(e.y, ndigits))
        m = (round(mid.x, ndigits), round(mid.y, ndigits))
        return ("arc", round(p.center.x, ndigits), round(p.center.y, ndigits), round(p.radius, ndigits), min(a, b), max(a, b), m)
    return (type(p).__name__, round(p.start_point().x, ndigits), round(p.start_point().y, ndigits), round(p.length, ndigits))


def _chain_primitives(primitives: Sequence[Primitive], endpoint_tol: float = 0.01) -> List[Contour]:
    """Chain primitives into closed or open contours within endpoint_tol."""
    contours: List[Contour] = []
    open_pool: List[Primitive] = []

    for p in primitives:
        if p.length < 1e-9:
            continue
        if isinstance(p, CircleSeg):
            contours.append(Contour(id=new_id(), primitives=[p], closed=True))
        elif isinstance(p, EllipseSeg) and abs((p.end_param - p.start_param) % (2 * math.pi)) < 1e-6:
            contours.append(Contour(id=new_id(), primitives=[p], closed=True))
        elif p.start_point().distance_to(p.end_point()) <= endpoint_tol and not isinstance(p, LineSeg):
            contours.append(Contour(id=new_id(), primitives=[p], closed=True))
        else:
            open_pool.append(p)

    used = [False] * len(open_pool)

    for i in range(len(open_pool)):
        if used[i]:
            continue
        used[i] = True
        chain: List[Primitive] = [open_pool[i]]

        # Grow forward from chain end
        while True:
            end_pt = chain[-1].end_point()
            best_idx = -1
            best_rev = False
            best_dist = endpoint_tol
            for j in range(len(open_pool)):
                if used[j]:
                    continue
                cand = open_pool[j]
                d_start = end_pt.distance_to(cand.start_point())
                if d_start <= best_dist:
                    best_dist = d_start
                    best_idx = j
                    best_rev = False
                d_end = end_pt.distance_to(cand.end_point())
                if d_end <= best_dist:
                    best_dist = d_end
                    best_idx = j
                    best_rev = True
            if best_idx < 0:
                break
            used[best_idx] = True
            nxt = open_pool[best_idx].reversed() if best_rev else open_pool[best_idx]
            chain.append(nxt)
            if chain[0].start_point().distance_to(chain[-1].end_point()) <= endpoint_tol:
                break

        # Grow backward from chain start if not yet closed
        if chain[0].start_point().distance_to(chain[-1].end_point()) > endpoint_tol:
            while True:
                start_pt = chain[0].start_point()
                best_idx = -1
                best_rev = False
                best_dist = endpoint_tol
                for j in range(len(open_pool)):
                    if used[j]:
                        continue
                    cand = open_pool[j]
                    d_end = start_pt.distance_to(cand.end_point())
                    if d_end <= best_dist:
                        best_dist = d_end
                        best_idx = j
                        best_rev = False
                    d_start = start_pt.distance_to(cand.start_point())
                    if d_start <= best_dist:
                        best_dist = d_start
                        best_idx = j
                        best_rev = True
                if best_idx < 0:
                    break
                used[best_idx] = True
                prv = open_pool[best_idx].reversed() if best_rev else open_pool[best_idx]
                chain.insert(0, prv)
                if chain[0].start_point().distance_to(chain[-1].end_point()) <= endpoint_tol:
                    break

        is_closed = chain[0].start_point().distance_to(chain[-1].end_point()) <= endpoint_tol and len(chain) >= 1
        # A single LineSeg cannot be a closed contour
        if len(chain) == 1 and isinstance(chain[0], LineSeg):
            is_closed = False
        contours.append(Contour(id=new_id(), primitives=chain, closed=is_closed))

    return contours


def _classify_contours_and_metrics(contours: List[Contour]) -> Tuple[Tuple[float, float, float, float], float, float]:
    """Classify external vs internal by containment depth parity; compute bbox, net area, perimeter."""
    polys: List[Optional[Polygon]] = []
    for c in contours:
        if c.closed:
            poly = primitives_to_polygon(c.primitives, chord_tol=0.05, conservative_outward=False)
            polys.append(poly if (not poly.is_empty and poly.area > 1e-6) else None)
        else:
            polys.append(None)

    for i, c in enumerate(contours):
        pi = polys[i]
        if pi is None:
            c.containment_depth = 0
            c.role = ContourRole.EXTERNAL
            continue
        rep_pt = pi.representative_point()
        depth = 0
        for j, pj in enumerate(polys):
            if i == j or pj is None:
                continue
            if pj.area > pi.area and pj.contains(rep_pt):
                depth += 1
        c.containment_depth = depth
        c.role = ContourRole.EXTERNAL if (depth % 2 == 0) else ContourRole.INTERNAL

    all_prims: List[Primitive] = []
    net_area = 0.0
    perimeter = 0.0
    for i, c in enumerate(contours):
        all_prims.extend(c.primitives)
        perimeter += c.perimeter
        poly = polys[i]
        if poly is not None:
            if c.role == ContourRole.EXTERNAL:
                net_area += poly.area
            else:
                net_area -= poly.area

    bbox = primitives_bbox(all_prims) if all_prims else (0.0, 0.0, 0.0, 0.0)
    return bbox, max(0.0, net_area), perimeter


def _validate_contours(
    primitives: Sequence[Primitive],
    contours: Sequence[Contour],
    unsupported: Counter,
    nonzero_z_count: int,
    zero_length_count: int,
    endpoint_tol: float,
) -> List[ValidationIssue]:
    issues: List[ValidationIssue] = []

    # Unsupported entities
    for etype, cnt in sorted(unsupported.items()):
        issues.append(
            ValidationIssue(
                code="unsupported_entity",
                severity=ValidationSeverity.WARNING,
                message=f"Unsupported entity type {etype} ({cnt} found); ignored on import.",
                count=cnt,
            )
        )

    if nonzero_z_count > 0:
        issues.append(
            ValidationIssue(
                code="non_planar_z",
                severity=ValidationSeverity.WARNING,
                message=f"Non-planar geometry: {nonzero_z_count} entity/vertex entries have non-zero Z.",
                count=nonzero_z_count,
            )
        )

    if zero_length_count > 0:
        issues.append(
            ValidationIssue(
                code="zero_length",
                severity=ValidationSeverity.WARNING,
                message=f"Zero-length entities detected ({zero_length_count}).",
                count=zero_length_count,
            )
        )

    # Duplicate entities
    sig_counts = Counter(_primitive_signature(p) for p in primitives if p.length >= 1e-6)
    dup_total = sum(cnt - 1 for cnt in sig_counts.values() if cnt > 1)
    if dup_total > 0:
        issues.append(
            ValidationIssue(
                code="duplicate_entity",
                severity=ValidationSeverity.WARNING,
                message=f"Duplicate or overlapping entities detected ({dup_total}).",
                count=dup_total,
            )
        )

    # Open contours & small gaps
    for c in contours:
        if not c.closed:
            gap = c.primitives[0].start_point().distance_to(c.primitives[-1].end_point()) if c.primitives else 0.0
            issues.append(
                ValidationIssue(
                    code="open_contour",
                    severity=ValidationSeverity.ERROR,
                    message=f"Open contour detected (endpoint gap {gap:.3f} mm).",
                    contour_id=c.id,
                )
            )
            if endpoint_tol < gap <= 2.0:
                issues.append(
                    ValidationIssue(
                        code="small_gap",
                        severity=ValidationSeverity.WARNING,
                        message=f"Small gap ({gap:.3f} mm) between contour endpoints; repairable.",
                        contour_id=c.id,
                    )
                )
        else:
            # Self-intersection check
            pts = sample_primitives(c.primitives, chord_tol=0.05)
            coords = [(p.x, p.y) for p in pts]
            if len(coords) >= 4:
                if coords[0] != coords[-1]:
                    coords.append(coords[0])
                poly = Polygon(coords)
                if not poly.is_valid:
                    issues.append(
                        ValidationIssue(
                            code="self_intersection",
                            severity=ValidationSeverity.ERROR,
                            message="Self-intersecting contour detected.",
                            contour_id=c.id,
                        )
                    )

    if not contours:
        issues.append(
            ValidationIssue(
                code="empty_geometry",
                severity=ValidationSeverity.ERROR,
                message="No supported 2D geometry found in DXF.",
            )
        )

    return issues


def import_dxf(
    path: str | Path,
    fallback_unit: str = "mm",
    endpoint_tol: float = 0.01,
    part_name: Optional[str] = None,
) -> SourcePart:
    """Import a 2D DXF file into an immutable SourcePart in millimetres."""
    file_path = Path(path)
    doc = ezdxf.readfile(str(file_path))
    msp = doc.modelspace()

    insunits = int(doc.header.get("$INSUNITS", 0))
    unit_was_missing = insunits not in INSUNITS_MAP
    if not unit_was_missing:
        unit_source, scale = INSUNITS_MAP[insunits]
    else:
        unit_source = fallback_unit if fallback_unit in UNIT_TO_MM else "mm"
        scale = UNIT_TO_MM[unit_source]

    primitives: List[Primitive] = []
    unsupported: Counter = Counter()
    nonzero_z_count = [0]
    zero_length_count = [0]

    _extract_entities(msp, scale, primitives, unsupported, nonzero_z_count, zero_length_count)

    contours = _chain_primitives(primitives, endpoint_tol=endpoint_tol)
    bbox, net_area, perimeter = _classify_contours_and_metrics(contours)
    issues = _validate_contours(
        primitives=primitives,
        contours=contours,
        unsupported=unsupported,
        nonzero_z_count=nonzero_z_count[0],
        zero_length_count=zero_length_count[0],
        endpoint_tol=endpoint_tol,
    )
    if unit_was_missing:
        issues.append(
            ValidationIssue(
                code="unit_missing",
                severity=ValidationSeverity.WARNING,
                message=f"$INSUNITS missing or unitless; imported using '{unit_source}'.",
            )
        )

    part = SourcePart(
        id=new_id(),
        name=part_name or file_path.stem,
        source_file=str(file_path),
        unit_source=unit_source,
        unit_was_missing=unit_was_missing,
        contours=contours,
        untouched_contours=copy.deepcopy(contours),
        bbox=bbox,
        net_area=net_area,
        perimeter=perimeter,
        validation_issues=issues,
        raw_dxf_filename=file_path.name,
    )
    part.source_hash = part.compute_source_hash()
    return part


def repair_part(
    part: SourcePart,
    actions: Sequence[str],
    endpoint_tol: float = 0.01,
    gap_close_tol: float = 2.0,
) -> SourcePart:
    """Run user-requested repairs only. Logs before/after in repair_history and keeps untouched_contours intact."""
    before_prims = [p for c in part.contours for p in c.primitives]
    before_summary = f"contours={len(part.contours)}, primitives={len(before_prims)}, issues={len(part.validation_issues)}"

    working_prims: List[Primitive] = list(before_prims)

    if "remove_zero_length" in actions:
        working_prims = [p for p in working_prims if p.length >= 1e-6]

    if "remove_duplicates" in actions:
        seen = set()
        deduped: List[Primitive] = []
        for p in working_prims:
            sig = _primitive_signature(p, ndigits=2)
            if sig not in seen:
                seen.add(sig)
                deduped.append(p)
        working_prims = deduped

    new_contours = _chain_primitives(working_prims, endpoint_tol=endpoint_tol)

    if "close_small_gaps" in actions:
        for c in new_contours:
            if not c.closed and c.primitives:
                s = c.primitives[0].start_point()
                e = c.primitives[-1].end_point()
                if e.distance_to(s) <= gap_close_tol:
                    c.primitives.append(LineSeg(e, s))
                    c.closed = True

    bbox, net_area, perimeter = _classify_contours_and_metrics(new_contours)
    remaining_issues = _validate_contours(
        primitives=[p for c in new_contours for p in c.primitives],
        contours=new_contours,
        unsupported=Counter(),
        nonzero_z_count=0,
        zero_length_count=0,
        endpoint_tol=endpoint_tol,
    )
    # Preserve unit_missing warning if it was present
    for old_issue in part.validation_issues:
        if old_issue.code == "unit_missing":
            remaining_issues.append(old_issue)

    part.contours = new_contours
    part.bbox = bbox
    part.net_area = net_area
    part.perimeter = perimeter
    part.validation_issues = remaining_issues
    part.source_hash = part.compute_source_hash()

    after_prims = [p for c in part.contours for p in c.primitives]
    after_summary = f"contours={len(part.contours)}, primitives={len(after_prims)}, issues={len(part.validation_issues)}"
    part.repair_history.append(
        RepairRecord(
            action=",".join(actions),
            timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            before_summary=before_summary,
            after_summary=after_summary,
        )
    )
    return part

