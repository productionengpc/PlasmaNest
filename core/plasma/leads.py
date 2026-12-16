"""Lead-in and lead-out generation with candidate scoring and exact collision rejection."""

from __future__ import annotations

import math
from typing import List, Optional, Sequence, Tuple

from shapely.geometry import LineString, Point, Polygon

from core.geometry import (
    ArcSeg,
    CircleSeg,
    LineSeg,
    Point2D,
    Primitive,
    primitives_to_polygon,
    sample_primitives,
)
from core.models import (
    Contour,
    ContourRole,
    Job,
    Lead,
    LeadKind,
    LeadSettings,
    LeadStyle,
    MachineProfile,
    PartInstance,
    SourcePart,
    new_id,
)


def _scrap_normal(contour: Contour, tangent: Tuple[float, float], attach_pt: Point2D, contour_poly: Polygon) -> Tuple[float, float]:
    """Return unit normal pointing toward the scrap side (outside for external, inside slug for internal)."""
    tx, ty = tangent
    left_n = (-ty, tx)
    right_n = (ty, -tx)
    eps = 0.05
    p_left = Point(attach_pt.x + left_n[0] * eps, attach_pt.y + left_n[1] * eps)
    left_is_inside = contour_poly.contains(p_left)
    if contour.role == ContourRole.EXTERNAL:
        # Scrap is OUTSIDE
        return right_n if left_is_inside else left_n
    else:
        # Slug is INSIDE
        return left_n if left_is_inside else right_n


def _build_lead_primitives(
    attach: Point2D,
    tangent: Tuple[float, float],
    scrap_n: Tuple[float, float],
    settings: LeadSettings,
    kind: LeadKind,
) -> Tuple[List[Primitive], Point2D]:
    """Construct straight or tangential arc lead-in / lead-out primitives and pierce/end point."""
    tx, ty = tangent
    nx, ny = scrap_n
    length = max(0.1, float(settings.length))
    angle_rad = math.radians(max(1.0, min(179.0, float(settings.angle_deg))))

    if settings.style == LeadStyle.STRAIGHT:
        # Lead-in approaches along +tangent -> comes from (-cos(a)*t + sin(a)*n)
        # Lead-out departs along +tangent -> goes to (+cos(a)*t + sin(a)*n)
        t_sign = -1.0 if kind == LeadKind.IN else 1.0
        vx = t_sign * math.cos(angle_rad) * tx + math.sin(angle_rad) * nx
        vy = t_sign * math.cos(angle_rad) * ty + math.sin(angle_rad) * ny
        other = Point2D(attach.x + vx * length, attach.y + vy * length)
        if kind == LeadKind.IN:
            return [LineSeg(other, attach)], other
        else:
            return [LineSeg(attach, other)], other

    # Tangential ARC lead
    r = max(0.2, float(settings.radius) if settings.radius > 0 else length)
    # Sweep angle determined by length / r (capped at max(angle_rad, pi/2) or 150 deg)
    sweep_rad = min(math.radians(150.0), max(math.radians(15.0), length / r))
    # Center lies along scrap_n at distance r from attach so arc is strictly tangent to contour at attach!
    cx = attach.x + nx * r
    cy = attach.y + ny * r
    center = Point2D(cx, cy)

    attach_ang = math.degrees(math.atan2(attach.y - cy, attach.x - cx)) % 360.0
    # Determine whether moving along +tangent at attach corresponds to CCW or CW around center
    # Radial vector from center to attach is (-nx, -ny)
    # Cross product ((-nx, -ny) x (tx, ty)) > 0 means +tangent is CCW around center
    cross = (-nx) * ty - (-ny) * tx
    ccw_along_cut = cross > 0

    sweep_deg = math.degrees(sweep_rad)
    if kind == LeadKind.IN:
        # Arc ends at attach_ang traveling in direction ccw_along_cut
        start_ang = (attach_ang - sweep_deg) % 360.0 if ccw_along_cut else (attach_ang + sweep_deg) % 360.0
        arc = ArcSeg(center=center, radius=r, start_angle_deg=start_ang, end_angle_deg=attach_ang, ccw=ccw_along_cut)
        return [arc], arc.start_point()
    else:
        # Arc starts at attach_ang traveling in direction ccw_along_cut
        end_ang = (attach_ang + sweep_deg) % 360.0 if ccw_along_cut else (attach_ang - sweep_deg) % 360.0
        arc = ArcSeg(center=center, radius=r, start_angle_deg=attach_ang, end_angle_deg=end_ang, ccw=ccw_along_cut)
        return [arc], arc.end_point()


def _lead_crosses_any_contour(
    lead_prims: Sequence[Primitive],
    attach: Point2D,
    own_contour_line: LineString,
    own_contour_poly: Polygon,
    contour_role: ContourRole,
    other_contour_lines: Sequence[LineString],
    other_instance_polys: Sequence[Polygon],
    existing_lead_lines: Sequence[LineString],
    sheet_bounds: Optional[Tuple[float, float, float, float]] = None,
) -> Tuple[bool, float]:
    """Exact collision test: returns (collides, min_clearance_to_others).

    Strictly guarantees:
    - External lead stays completely outside own_contour_poly (in scrap).
    - Internal lead stays completely inside own_contour_poly (in slug).
    - Lead NEVER crosses or enters any other part's polygon or contour.
    """
    pts = sample_primitives(lead_prims, chord_tol=0.02)
    coords = [(p.x, p.y) for p in pts]
    if len(coords) < 2:
        return True, 0.0
    lead_line = LineString(coords)

    # Sheet boundary check
    if sheet_bounds is not None:
        sx0, sy0, sx1, sy1 = sheet_bounds
        lx0, ly0, lx1, ly1 = lead_line.bounds
        if lx0 < sx0 - 1e-4 or ly0 < sy0 - 1e-4 or lx1 > sx1 + 1e-4 or ly1 > sy1 + 1e-4:
            return True, 0.0

    # Trim small epsilon near attach point so tangential touch at attach is allowed,
    # while crossing own contour anywhere else is strictly rejected!
    trim_dist = min(0.2, lead_line.length * 0.15)
    if lead_line.length > trim_dist * 2.0:
        p0 = Point(coords[0])
        pa = Point(attach.x, attach.y)
        if p0.distance(pa) < 0.05:
            trimmed = _trim_linestring(lead_line, start_trim=trim_dist, end_trim=0.0)
        else:
            trimmed = _trim_linestring(lead_line, start_trim=0.0, end_trim=trim_dist)
    else:
        trimmed = lead_line

    if trimmed.intersects(own_contour_line):
        return True, 0.0

    # Verify the ENTIRE trimmed lead lies on the correct side of its own contour
    if not own_contour_poly.is_empty:
        if contour_role == ContourRole.EXTERNAL:
            if trimmed.intersects(own_contour_poly):
                return True, 0.0
        else:
            if not own_contour_poly.covers(trimmed):
                return True, 0.0

    min_clear = 1e6

    # Strictly reject entering or touching ANY neighboring part's solid polygon (with safety margin)
    for opoly in other_instance_polys:
        if lead_line.intersects(opoly):
            return True, 0.0
        d = lead_line.distance(opoly)
        if d < min_clear:
            min_clear = d

    for other in other_contour_lines:
        if lead_line.intersects(other):
            return True, 0.0
        d = lead_line.distance(other)
        if d < min_clear:
            min_clear = d

    for ex_lead in existing_lead_lines:
        if trimmed.intersects(ex_lead):
            return True, 0.0
        d = trimmed.distance(ex_lead)
        if d < min_clear:
            min_clear = d

    return False, min_clear


def _trim_linestring(line: LineString, start_trim: float, end_trim: float) -> LineString:
    L = line.length
    if L <= start_trim + end_trim + 1e-6:
        return line
    n = max(8, len(line.coords))
    d0 = start_trim
    d1 = L - end_trim
    pts = [line.interpolate(d0 + (d1 - d0) * i / n) for i in range(n + 1)]
    return LineString([(p.x, p.y) for p in pts])


def _primitive_point_and_tangent(prim: Primitive, t: float) -> Tuple[Point2D, Tuple[float, float]]:
    """Evaluate exact point and unit tangent vector at parameter t in [0, 1] for any Primitive."""
    t = max(0.0, min(1.0, float(t)))
    if isinstance(prim, LineSeg):
        p = Point2D(
            prim.start.x + (prim.end.x - prim.start.x) * t,
            prim.start.y + (prim.end.y - prim.start.y) * t,
        )
        dx, dy = prim.end.x - prim.start.x, prim.end.y - prim.start.y
        L = math.hypot(dx, dy)
        return p, ((dx / L, dy / L) if L > 1e-12 else (1.0, 0.0))
    if isinstance(prim, CircleSeg):
        ang = 2.0 * math.pi * t * (1.0 if prim.ccw else -1.0)
        p = Point2D(prim.center.x + prim.radius * math.cos(ang), prim.center.y + prim.radius * math.sin(ang))
        tan = (-math.sin(ang), math.cos(ang)) if prim.ccw else (math.sin(ang), -math.cos(ang))
        return p, tan
    if isinstance(prim, ArcSeg):
        sweep = prim.sweep_deg() if callable(prim.sweep_deg) else prim.sweep_deg
        ang_deg = prim.start_angle_deg + (sweep * t if prim.ccw else -sweep * t)
        rad = math.radians(ang_deg)
        p = Point2D(prim.center.x + prim.radius * math.cos(rad), prim.center.y + prim.radius * math.sin(rad))
        tan = (-math.sin(rad), math.cos(rad)) if prim.ccw else (math.sin(rad), -math.cos(rad))
        return p, tan
    # EllipseSeg / SplineSeg fallback via dense sampling
    pts = prim.sample_points(chord_tol=0.02)
    if len(pts) < 2:
        return prim.start_point(), (1.0, 0.0)
    idx = min(len(pts) - 2, max(0, int(t * (len(pts) - 1))))
    p0, p1 = pts[idx], pts[idx + 1]
    dx, dy = p1.x - p0.x, p1.y - p0.y
    L = math.hypot(dx, dy)
    return p0, ((dx / L, dy / L) if L > 1e-12 else (1.0, 0.0))


def _candidate_attach_points(contour: Contour) -> List[Tuple[int, float, Point2D, Tuple[float, float], float]]:
    """Generate (prim_idx, t, point, tangent, edge_length) candidates avoiding corners."""
    cands: List[Tuple[int, float, Point2D, Tuple[float, float], float]] = []
    for idx, prim in enumerate(contour.primitives):
        L = prim.length
        if L < 1e-4:
            continue
        if isinstance(prim, CircleSeg):
            for k in range(8):
                t = k / 8.0
                pt, tan = _primitive_point_and_tangent(prim, t)
                cands.append((idx, t, pt, tan, L))
        else:
            # Prefer midpoint first, then 0.3 and 0.7 (away from corners!)
            for t in (0.5, 0.3, 0.7):
                pt, tan = _primitive_point_and_tangent(prim, t)
                cands.append((idx, t, pt, tan, L))
    return cands


def generate_leads_for_instance(
    job: Job,
    inst: PartInstance,
    profile: MachineProfile,
) -> List[Lead]:
    """Generate lead-in and lead-out for every valid cutting contour of `inst` only.

    Touches ONLY `inst`. Rejects any colliding lead; if no candidate passes, flags the contour
    and leaves it without a lead (never falls back to an arbitrary position).
    """
    part: SourcePart = job.parts[inst.source_part_id]
    contours = inst.kerf_contours if inst.kerf_contours else inst.contours

    # Laser cutting does not require lead-in / lead-out
    if getattr(profile, "cutting_process", "plasma") == "laser":
        for c in contours:
            c.flagged_no_lead = False
            c.no_lead_reason = ""
        inst.leads = []
        return []

    # Collect obstacle contour linestrings from sibling contours and other instances on the same sheet
    sheet = next((s for s in job.sheets if s.id == inst.sheet_id), None)
    sheet_bounds = (0.0, 0.0, sheet.width, sheet.height) if sheet is not None else None

    other_instance_lines: List[LineString] = []
    other_instance_polys: List[Polygon] = []
    other_existing_leads: List[LineString] = []
    safety_pad = 0.25  # mm clearance from neighboring parts
    if inst.sheet_id is not None:
        for other_inst in job.instances_on_sheet(inst.sheet_id):
            if other_inst.id == inst.id:
                continue
            oc_list = other_inst.kerf_contours if other_inst.kerf_contours else other_inst.contours
            for oc in oc_list:
                pts = sample_primitives(oc.primitives, chord_tol=0.05)
                if len(pts) >= 2:
                    if oc.closed and pts[0].distance_to(pts[-1]) > 1e-6:
                        pts.append(pts[0])
                    other_instance_lines.append(LineString([(p.x, p.y) for p in pts]))
                if oc.closed and oc.role == ContourRole.EXTERNAL:
                    opoly = primitives_to_polygon(oc.primitives, chord_tol=0.05, conservative_outward=True)
                    if not opoly.is_empty:
                        other_instance_polys.append(opoly.buffer(safety_pad, join_style=2))
            for ol in other_inst.leads:
                lpts = sample_primitives(ol.primitives, chord_tol=0.05)
                if len(lpts) >= 2:
                    other_existing_leads.append(LineString([(p.x, p.y) for p in lpts]))

    contour_polys = {}
    contour_lines = {}
    for c in contours:
        contour_polys[c.id] = primitives_to_polygon(c.primitives, chord_tol=0.02, conservative_outward=False)
        pts = sample_primitives(c.primitives, chord_tol=0.01)
        if len(pts) >= 2:
            if c.closed and pts[0].distance_to(pts[-1]) > 1e-6:
                pts.append(pts[0])
            contour_lines[c.id] = LineString([(p.x, p.y) for p in pts])
        else:
            contour_lines[c.id] = LineString()

    generated_leads: List[Lead] = []
    existing_lead_lines: List[LineString] = list(other_existing_leads)

    for c in contours:
        c.flagged_no_lead = False
        c.no_lead_reason = ""
        if not c.closed or c.id not in contour_polys or contour_polys[c.id].is_empty:
            c.flagged_no_lead = True
            c.no_lead_reason = "Contour is open or degenerate."
            continue

        c_poly = contour_polys[c.id]
        own_line = contour_lines[c.id]
        sibling_lines = [contour_lines[oc.id] for oc in contours if oc.id != c.id and not contour_lines[oc.id].is_empty]
        all_other_lines = sibling_lines + other_instance_lines

        # Effective lead-in settings (contour override > part override > profile default)
        in_cfg = c.lead_in_override or part.lead_in_override or profile.lead_in
        out_cfg = c.lead_out_override or part.lead_out_override or profile.lead_out

        best_lead_in: Optional[Lead] = None
        best_attach_info: Optional[Tuple[Point2D, Tuple[float, float], Tuple[float, float]]] = None

        if in_cfg.enabled:
            cands = _candidate_attach_points(c)
            # Build sequence of LeadSettings to try: configured first, then relative scaled for small internal holes
            configs_to_try: List[LeadSettings] = [in_cfg]
            if profile.relative_hole_leads and c.role == ContourRole.INTERNAL:
                rep = c_poly.representative_point()
                r_in = rep.distance(c_poly.exterior)
                if r_in >= 0.75:
                    rel_len = min(in_cfg.length, max(0.6, r_in * 0.70))
                    rel_rad = min(in_cfg.radius, max(0.5, r_in * 0.50))
                    configs_to_try.append(
                        LeadSettings(
                            enabled=True,
                            style=in_cfg.style,
                            length=rel_len,
                            angle_deg=in_cfg.angle_deg,
                            radius=rel_rad,
                        )
                    )
                    # Also try clean radial/angled straight lead from near hole center if arc still tight
                    configs_to_try.append(
                        LeadSettings(
                            enabled=True,
                            style=LeadStyle.STRAIGHT,
                            length=min(in_cfg.length, max(0.6, r_in * 0.80)),
                            angle_deg=90.0,
                            radius=rel_rad,
                        )
                    )

            for try_cfg in configs_to_try:
                best_score = -1e12
                for prim_idx, t, attach, tangent, edge_len in cands:
                    scrap_n = _scrap_normal(c, tangent, attach, c_poly)
                    lead_prims, pierce_pt = _build_lead_primitives(attach, tangent, scrap_n, try_cfg, LeadKind.IN)

                    # Verify pierce point is strictly in scrap (outside external) or slug (inside internal)
                    p_pt = Point(pierce_pt.x, pierce_pt.y)
                    if c.role == ContourRole.EXTERNAL:
                        if c_poly.contains(p_pt):
                            continue
                    else:
                        if not c_poly.contains(p_pt):
                            continue

                    collides, clearance = _lead_crosses_any_contour(
                        lead_prims=lead_prims,
                        attach=attach,
                        own_contour_line=own_line,
                        own_contour_poly=c_poly,
                        contour_role=c.role,
                        other_contour_lines=all_other_lines,
                        other_instance_polys=other_instance_polys,
                        existing_lead_lines=existing_lead_lines,
                        sheet_bounds=sheet_bounds,
                    )
                    if collides:
                        continue

                    center_bonus = 10.0 * (1.0 - abs(t - 0.5) * 2.0)
                    len_bonus = min(edge_len, 50.0) * 0.5
                    clear_bonus = min(clearance, 30.0) * 1.5
                    func_penalty = -500.0 if prim_idx in c.functional_edge_indices else 0.0
                    score = center_bonus + len_bonus + clear_bonus + func_penalty

                    if score > best_score:
                        best_score = score
                        best_lead_in = Lead(
                            id=new_id(),
                            contour_id=c.id,
                            kind=LeadKind.IN,
                            style=try_cfg.style,
                            primitives=lead_prims,
                            pierce_point=pierce_pt,
                            attach_point=attach,
                            length=try_cfg.length,
                            angle_deg=try_cfg.angle_deg,
                            radius=try_cfg.radius,
                        )
                        best_attach_info = (attach, tangent, scrap_n)
                if best_lead_in is not None:
                    break

            if best_lead_in is None:
                c.flagged_no_lead = True
                c.no_lead_reason = (
                    f"No collision-free lead-in candidate fits for {c.role.value} contour {c.id} "
                    f"(length={in_cfg.length:.2f} mm)."
                )
            else:
                generated_leads.append(best_lead_in)
                lpts = sample_primitives(best_lead_in.primitives, chord_tol=0.05)
                if len(lpts) >= 2:
                    existing_lead_lines.append(LineString([(p.x, p.y) for p in lpts]))

        # Lead-out (at same attach point if lead-in succeeded, or best collision-free point)
        if out_cfg.enabled and best_attach_info is not None:
            attach, tangent, scrap_n = best_attach_info
            out_prims, end_pt = _build_lead_primitives(attach, tangent, scrap_n, out_cfg, LeadKind.OUT)
            p_end = Point(end_pt.x, end_pt.y)
            in_valid_side = (not c_poly.contains(p_end)) if c.role == ContourRole.EXTERNAL else c_poly.contains(p_end)
            if in_valid_side:
                collides, _ = _lead_crosses_any_contour(
                    lead_prims=out_prims,
                    attach=attach,
                    own_contour_line=own_line,
                    own_contour_poly=c_poly,
                    contour_role=c.role,
                    other_contour_lines=all_other_lines,
                    other_instance_polys=other_instance_polys,
                    existing_lead_lines=other_existing_leads,  # allow touching its own lead-in at attach
                    sheet_bounds=sheet_bounds,
                )
                if not collides:
                    lead_out = Lead(
                        id=new_id(),
                        contour_id=c.id,
                        kind=LeadKind.OUT,
                        style=out_cfg.style,
                        primitives=out_prims,
                        pierce_point=end_pt,
                        attach_point=attach,
                        length=out_cfg.length,
                        angle_deg=out_cfg.angle_deg,
                        radius=out_cfg.radius,
                    )
                    generated_leads.append(lead_out)
                    lpts = sample_primitives(lead_out.primitives, chord_tol=0.05)
                    if len(lpts) >= 2:
                        existing_lead_lines.append(LineString([(p.x, p.y) for p in lpts]))

    inst.leads = generated_leads
    return generated_leads

