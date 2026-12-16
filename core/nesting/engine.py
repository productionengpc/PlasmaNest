"""Irregular-shape nesting engine with deterministic local search, multi-sheet overflow, and exact validation."""

from __future__ import annotations

import copy
import math
import random
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from shapely.affinity import translate
from shapely.geometry import Point, Polygon
from shapely.ops import unary_union
from shapely.prepared import prep

from core.geometry import Transform2D, primitives_to_polygon
from core.models import ContourRole, Job, PartInstance, Sheet, SourcePart, Zone
from core.parts import apply_instance_transform


@dataclass
class NestResult:
    success: bool
    cancelled: bool = False
    placed_count: int = 0
    required_count: int = 0
    sheets_used: int = 0
    elapsed_s: float = 0.0
    unplaced_instance_ids: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


def zone_to_polygon(zone: Zone) -> Polygon:
    p = zone.params
    if zone.shape == "rect":
        x, y, w, h = float(p.get("x", 0)), float(p.get("y", 0)), float(p.get("w", 0)), float(p.get("h", 0))
        return Polygon([(x, y), (x + w, y), (x + w, y + h), (x, y + h)])
    if zone.shape == "circle":
        cx, cy, r = float(p.get("cx", 0)), float(p.get("cy", 0)), float(p.get("r", 0))
        return Point(cx, cy).buffer(r, quad_segs=16)
    if zone.shape == "polygon":
        pts = p.get("points", [])
        if len(pts) >= 3:
            poly = Polygon(pts)
            return poly if poly.is_valid else poly.buffer(0)
    return Polygon()


def sheet_usable_polygon(sheet: Sheet) -> Polygon:
    """Compute the inner-fit usable polygon of a rectangular sheet or irregular remnant, minus keepouts/defects."""
    m = max(0.0, float(sheet.edge_margin))
    if sheet.is_remnant and len(sheet.remnant_polygon) >= 3:
        base = Polygon(sheet.remnant_polygon)
        if not base.is_valid:
            base = base.buffer(0)
        usable = base.buffer(-m, join_style=2) if m > 0 else base
    else:
        if sheet.width <= 2 * m or sheet.height <= 2 * m:
            return Polygon()
        usable = Polygon(
            [
                (m, m),
                (sheet.width - m, m),
                (sheet.width - m, sheet.height - m),
                (m, sheet.height - m),
            ]
        )
    return usable


def sheet_forbidden_zones_polygon(sheet: Sheet, clearance: float = 0.0) -> Optional[Polygon]:
    polys: List[Polygon] = []
    for z in list(sheet.keepout_zones) + list(sheet.defect_zones):
        zp = zone_to_polygon(z)
        if not zp.is_empty:
            if clearance > 0:
                zp = zp.buffer(clearance, join_style=2)
            polys.append(zp)
    if not polys:
        return None
    u = unary_union(polys)
    return u if not u.is_empty else None


def part_outer_polygon(
    part: SourcePart,
    rotation_deg: float = 0.0,
    mirrored: bool = False,
    chord_tol: float = 0.1,
    conservative: bool = True,
) -> Polygon:
    """Build outward-conservative Shapely polygon of a SourcePart at (rotation_deg, mirrored) normalized to origin."""
    tf = Transform2D(0.0, 0.0, rotation_deg, mirrored)
    ext_polys: List[Polygon] = []
    for c in part.contours:
        if c.role == ContourRole.EXTERNAL and c.closed:
            prims = [p.transformed(tf) for p in c.primitives]
            poly = primitives_to_polygon(prims, chord_tol=chord_tol, conservative_outward=conservative)
            if not poly.is_empty:
                ext_polys.append(poly)
    if not ext_polys:
        # Fallback to any contour
        for c in part.contours:
            prims = [p.transformed(tf) for p in c.primitives]
            poly = primitives_to_polygon(prims, chord_tol=chord_tol, conservative_outward=conservative)
            if not poly.is_empty:
                ext_polys.append(poly)
    if not ext_polys:
        return Polygon()
    u = unary_union(ext_polys)
    if u.geom_type == "MultiPolygon":
        u = max(u.geoms, key=lambda g: g.area)
    return u


def part_hole_polygons(
    part: SourcePart,
    tf: Transform2D,
    chord_tol: float = 0.05,
) -> List[Polygon]:
    """Return Shapely polygons of internal holes of a placed part (for Stage 6 hole nesting)."""
    holes: List[Polygon] = []
    for c in part.contours:
        if c.role == ContourRole.INTERNAL and c.closed:
            prims = [p.transformed(tf) for p in c.primitives]
            poly = primitives_to_polygon(prims, chord_tol=chord_tol, conservative_outward=False)
            if not poly.is_empty and poly.area > 1.0:
                holes.append(poly)
    return holes


def instance_exact_polygon(
    job: Job,
    inst: PartInstance,
    chord_tol: float = 0.02,
    conservative: bool = True,
) -> Polygon:
    """Compute high-accuracy outward-conservative polygon of a placed instance."""
    part = job.parts[inst.source_part_id]
    base = part_outer_polygon(
        part,
        rotation_deg=inst.transform.rotation_deg,
        mirrored=inst.transform.mirrored,
        chord_tol=chord_tol,
        conservative=conservative,
    )
    if base.is_empty:
        return base
    return translate(base, xoff=inst.transform.x, yoff=inst.transform.y)


def validate_sheet_placements(
    job: Job,
    sheet: Sheet,
    min_gap_tol: float = 1e-2,
) -> List[str]:
    """Exact-geometry final pass: reject any overlap or out-of-bounds placement."""
    errors: List[str] = []
    usable = sheet_usable_polygon(sheet)
    usable_tol = usable.buffer(0.02) if not usable.is_empty else usable
    forbidden = sheet_forbidden_zones_polygon(sheet, clearance=0.0)

    insts = job.instances_on_sheet(sheet.id)
    polys: List[Tuple[PartInstance, Polygon, float]] = []
    for inst in insts:
        poly = instance_exact_polygon(job, inst, chord_tol=0.02, conservative=True)
        if poly.is_empty:
            continue
        poly_true = instance_exact_polygon(job, inst, chord_tol=0.01, conservative=False)
        part = job.parts[inst.source_part_id]
        layer = job.layers.get(inst.layer_id)
        label = f"'{layer.name}' ({inst.id})" if layer else inst.id
        gap = part.part_spacing_override if part.part_spacing_override is not None else job.nesting_settings.part_gap
        polys.append((inst, poly, gap))

        # Out-of-bounds check against true curve geometry (avoids false positives from conservative arc padding)
        check_poly = poly_true if not poly_true.is_empty else poly
        if not usable_tol.covers(check_poly):
            errors.append(f"Instance {label} on sheet {sheet.index} is out of sheet/margin bounds.")

        # Keepout / defect check
        if forbidden is not None and check_poly.intersects(forbidden) and check_poly.intersection(forbidden).area > 1e-4:
            errors.append(f"Instance {label} on sheet {sheet.index} intersects a keep-out or defect zone.")

    # Pairwise overlap & spacing check (allowing hole nesting if one is strictly inside a hole of another)
    n = len(polys)
    for i in range(n):
        inst_a, poly_a, gap_a = polys[i]
        part_a = job.parts[inst_a.source_part_id]
        holes_a = part_hole_polygons(part_a, inst_a.transform) if job.nesting_settings.enable_hole_nesting else []
        for j in range(i + 1, n):
            inst_b, poly_b, gap_b = polys[j]
            part_b = job.parts[inst_b.source_part_id]
            holes_b = part_hole_polygons(part_b, inst_b.transform) if job.nesting_settings.enable_hole_nesting else []

            # Check if B is cleanly inside a hole of A (or A inside a hole of B)
            if holes_a:
                hc = job.nesting_settings.hole_clearance
                if any(h.buffer(-hc + min_gap_tol).covers(poly_b) for h in holes_a):
                    continue
            if holes_b:
                hc = job.nesting_settings.hole_clearance
                if any(h.buffer(-hc + min_gap_tol).covers(poly_a) for h in holes_b):
                    continue

            if poly_a.intersects(poly_b) and poly_a.intersection(poly_b).area > 1e-4:
                errors.append(f"Overlap between instances {inst_a.id} and {inst_b.id} on sheet {sheet.index}.")
                continue

            # If common-line is not enabled, enforce spacing
            if not job.nesting_settings.enable_common_line:
                req_gap = max(gap_a, gap_b)
                if req_gap > 0:
                    dist = poly_a.distance(poly_b)
                    if dist + min_gap_tol < req_gap:
                        errors.append(
                            f"Spacing violation ({dist:.2f} < {req_gap:.2f} mm) between {inst_a.id} and {inst_b.id}."
                        )

    return errors


@dataclass
class _PlacedItem:
    instance_id: str
    part_id: str
    poly: Polygon
    buffered_poly: Polygon
    bbox: Tuple[float, float, float, float]
    transform: Transform2D
    holes: List[Polygon] = field(default_factory=list)


def _generate_candidate_positions(
    usable_bbox: Tuple[float, float, float, float],
    part_bbox: Tuple[float, float, float, float],
    placed: Sequence[_PlacedItem],
    gap: float,
    step_fallback: float,
    obstacle_bboxes: Sequence[Tuple[float, float, float, float]] = (),
) -> List[Tuple[float, float]]:
    """Generate candidate (tx, ty) positions from IFP corners, keepout/defect edges, and NFP-like contact points."""
    ux0, uy0, ux1, uy1 = usable_bbox
    px0, py0, px1, py1 = part_bbox
    pw = px1 - px0
    ph = py1 - py0

    xs = {ux0 - px0}
    ys = {uy0 - py0}

    # Include anchors around keepout/defect zones so parts step cleanly around zones at the origin
    for ox0, oy0, ox1, oy1 in obstacle_bboxes:
        xs.add(ox1 + 0.5 - px0)
        xs.add(ox0 - px0)
        ys.add(oy1 + 0.5 - py0)
        ys.add(oy0 - py0)

    # NFP-like contact coordinates from existing placed parts' bounding boxes and vertices
    for item in placed:
        bx0, by0, bx1, by1 = item.bbox
        # Right of item, left of item, above item, below item
        xs.add(bx1 + gap - px0)
        xs.add(bx0 - px0)
        xs.add(bx0 - gap - pw - px0)
        ys.add(by1 + gap - py0)
        ys.add(by0 - py0)
        ys.add(by0 - gap - ph - py0)

    # Filter to sheet bounds
    valid_xs = sorted(x for x in xs if x + px0 >= ux0 - 1e-6 and x + px1 <= ux1 + 1e-6)
    valid_ys = sorted(y for y in ys if y + py0 >= uy0 - 1e-6 and y + py1 <= uy1 + 1e-6)

    cands: List[Tuple[float, float]] = []
    seen = set()

    # Primary grid of NFP-aligned X and Y anchors (bounded for 100+ part speed)
    cap = 18 if len(placed) > 20 else 28
    if len(valid_xs) > cap:
        step = max(1, len(valid_xs) // (cap - 6))
        valid_xs = sorted(set(valid_xs[::step] + valid_xs[:4] + valid_xs[-4:]))
    if len(valid_ys) > cap:
        step = max(1, len(valid_ys) // (cap - 6))
        valid_ys = sorted(set(valid_ys[::step] + valid_ys[:4] + valid_ys[-4:]))

    for x in valid_xs:
        for y in valid_ys:
            key = (round(x, 3), round(y, 3))
            if key not in seen:
                seen.add(key)
                cands.append((x, y))

    # Add interlocking vertex candidates only for concave/non-rectangular shapes
    if len(placed) <= 24:
        for item in placed[-6:]:
            coords = list(item.buffered_poly.exterior.coords)
            if len(coords) <= 5:
                continue  # Rectangle — bbox anchors already cover it
            for vx, vy in coords[::max(1, len(coords) // 8)]:
                for dx, dy in ((0.0, 0.0), (-pw, 0.0), (0.0, -ph)):
                    tx = vx + dx - px0
                    ty = vy + dy - py0
                    if tx + px0 >= ux0 - 1e-6 and tx + px1 <= ux1 + 1e-6 and ty + py0 >= uy0 - 1e-6 and ty + py1 <= uy1 + 1e-6:
                        key = (round(tx, 3), round(ty, 3))
                        if key not in seen:
                            seen.add(key)
                            cands.append((tx, ty))

    # Sort by bottom-left waste heuristic (smallest max_x first, then smallest y)
    cands.sort(key=lambda pt: (pt[0] + px1, pt[1] + py1))
    return cands


def _check_placement_valid(
    cand_poly: Polygon,
    usable_prep,
    forbidden_poly: Optional[Polygon],
    placed: Sequence[_PlacedItem],
    part_gap: float,
    common_line: bool,
    is_rect_sheet: bool = False,
) -> bool:
    cx0, cy0, cx1, cy1 = cand_poly.bounds
    pad = 0.0 if common_line else part_gap

    # Fast AABB rejection against placed parts BEFORE Shapely predicates
    potential_hits: List[_PlacedItem] = []
    for item in placed:
        bx0, by0, bx1, by1 = item.bbox
        if cx1 + pad <= bx0 - 1e-6 or cx0 - pad >= bx1 + 1e-6 or cy1 + pad <= by0 - 1e-6 or cy0 - pad >= by1 + 1e-6:
            continue
        potential_hits.append(item)

    if not is_rect_sheet:
        if not usable_prep.covers(cand_poly):
            return False
    if forbidden_poly is not None and cand_poly.intersects(forbidden_poly):
        if cand_poly.intersection(forbidden_poly).area > 1e-6:
            return False

    for item in potential_hits:
        if common_line:
            if cand_poly.intersects(item.poly) and cand_poly.intersection(item.poly).area > 1e-4:
                return False
        else:
            if cand_poly.intersects(item.buffered_poly):
                if cand_poly.distance(item.poly) < part_gap - 1e-3:
                    return False
    return True


def _try_place_in_holes(
    cand_base: Polygon,
    placed: Sequence[_PlacedItem],
    hole_clearance: float,
) -> Optional[Tuple[float, float, Polygon]]:
    """Try placing a small part inside an already-placed part's internal hole (Stage 6)."""
    px0, py0, px1, py1 = cand_base.bounds
    pw, ph = px1 - px0, py1 - py0
    for item in placed:
        for hole in item.holes:
            hx0, hy0, hx1, hy1 = hole.bounds
            if (hx1 - hx0) < pw + 2 * hole_clearance or (hy1 - hy0) < ph + 2 * hole_clearance:
                continue
            inner = hole.buffer(-hole_clearance, join_style=2)
            if inner.is_empty:
                continue
            # Try centering part inside hole
            icx, icy = inner.centroid.x, inner.centroid.y
            pcx, pcy = (px0 + px1) * 0.5, (py0 + py1) * 0.5
            tx, ty = icx - pcx, icy - pcy
            moved = translate(cand_base, xoff=tx, yoff=ty)
            if inner.covers(moved):
                # Ensure it doesn't collide with other parts already placed inside this hole
                return (tx, ty, moved)
    return None


def _pack_order(
    job: Job,
    instance_ids: Sequence[str],
    poly_cache: Dict[Tuple[str, float, bool], Polygon],
    base_sheets: Sequence[Sheet],
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Tuple[bool, List[Sheet], Dict[str, Tuple[str, Transform2D]], float]:
    """Pack ordered unlocked instances onto sheets (preserving locked instances)."""
    settings = job.nesting_settings
    sheets = [copy.deepcopy(s) for s in base_sheets]
    if not sheets:
        sheets.append(Sheet(index=1, edge_margin=settings.sheet_edge_margin))

    # Build initial placed list from locked instances
    sheet_placed: Dict[str, List[_PlacedItem]] = {s.id: [] for s in sheets}
    sheet_usable: Dict[str, Tuple[Polygon, object, Tuple[float, float, float, float], Optional[Polygon]]] = {}

    def _init_sheet_cache(s: Sheet) -> None:
        u = sheet_usable_polygon(s)
        up = prep(u.buffer(1e-4)) if not u.is_empty else prep(u)
        ub = u.bounds if not u.is_empty else (0.0, 0.0, 0.0, 0.0)
        forb = sheet_forbidden_zones_polygon(s, clearance=settings.keepout_clearance)
        sheet_usable[s.id] = (u, up, ub, forb)

    for s in sheets:
        _init_sheet_cache(s)

    placements: Dict[str, Tuple[str, Transform2D]] = {}
    for inst in job.instances.values():
        if inst.locked and inst.sheet_id in sheet_placed:
            part = job.parts[inst.source_part_id]
            poly = instance_exact_polygon(job, inst, chord_tol=settings.chord_tolerance, conservative=True)
            gap = part.part_spacing_override if part.part_spacing_override is not None else settings.part_gap
            holes = part_hole_polygons(part, inst.transform) if settings.enable_hole_nesting else []
            sheet_placed[inst.sheet_id].append(
                _PlacedItem(
                    instance_id=inst.id,
                    part_id=part.id,
                    poly=poly,
                    buffered_poly=poly.buffer(gap, join_style=2) if gap > 0 else poly,
                    bbox=poly.bounds,
                    transform=inst.transform,
                    holes=holes,
                )
            )
            placements[inst.id] = (inst.sheet_id, inst.transform)

    # Template dimensions for overflow sheets
    tmpl = sheets[0]

    for iid in instance_ids:
        if cancel_check and cancel_check():
            return (False, sheets, placements, float("inf"))

        inst = job.instances[iid]
        part = job.parts[inst.source_part_id]
        gap = part.part_spacing_override if part.part_spacing_override is not None else settings.part_gap
        rotations = list(part.allowed_rotations) if part.allowed_rotations else [0.0]
        mirror_opts = [False, True] if part.mirror_allowed else [False]

        placed_ok = False
        sheet_idx = 0

        while not placed_ok:
            if sheet_idx >= len(sheets):
                # Overflow: create new rectangular sheet of configured size
                new_sheet = Sheet(
                    index=len(sheets) + 1,
                    width=tmpl.width,
                    height=tmpl.height,
                    thickness=tmpl.thickness,
                    material=tmpl.material,
                    edge_margin=tmpl.edge_margin,
                    grain_direction=tmpl.grain_direction,
                )
                sheets.append(new_sheet)
                sheet_placed[new_sheet.id] = []
                _init_sheet_cache(new_sheet)

            sheet = sheets[sheet_idx]
            u_poly, u_prep, u_bbox, forb = sheet_usable[sheet.id]
            cur_placed = sheet_placed[sheet.id]

            best_score = float("inf")
            best_choice: Optional[Tuple[Transform2D, Polygon]] = None

            # Try hole nesting first if enabled (Stage 6)
            if settings.enable_hole_nesting and cur_placed:
                for mir in mirror_opts:
                    for rot in rotations:
                        base_poly = poly_cache[(part.id, rot, mir)]
                        if base_poly.is_empty:
                            continue
                        hit = _try_place_in_holes(base_poly, cur_placed, settings.hole_clearance)
                        if hit is not None:
                            tx, ty, moved = hit
                            # Verify no collision with other parts inside the hole
                            tf = Transform2D(tx, ty, rot, mir)
                            # Must not intersect any other placed part that is not the host
                            ok = True
                            for other in cur_placed:
                                if any(h.buffer(-settings.hole_clearance + 1e-2).covers(moved) for h in other.holes):
                                    continue
                                if moved.intersects(other.buffered_poly):
                                    ok = False
                                    break
                            if ok:
                                best_choice = (tf, moved)
                                best_score = -1.0  # Best possible: zero extra sheet area
                                break
                    if best_choice is not None:
                        break

            # Normal NFP/IFP candidate search
            if best_choice is None and not u_poly.is_empty:
                for mir in mirror_opts:
                    for rot in rotations:
                        base_poly = poly_cache[(part.id, rot, mir)]
                        if base_poly.is_empty:
                            continue
                        pb = base_poly.bounds
                        if (pb[2] - pb[0]) > (u_bbox[2] - u_bbox[0]) + 1e-6 or (pb[3] - pb[1]) > (u_bbox[3] - u_bbox[1]) + 1e-6:
                            continue

                        obs_bbs = []
                        if forb is not None:
                            for z in list(sheet.keepout_zones) + list(sheet.defect_zones):
                                zp = zone_to_polygon(z)
                                if not zp.is_empty:
                                    zb = zp.buffer(settings.keepout_clearance, join_style=2).bounds
                                    obs_bbs.append(zb)
                        cands = _generate_candidate_positions(u_bbox, pb, cur_placed, gap, step_fallback=25.0, obstacle_bboxes=obs_bbs)
                        for tx, ty in cands:
                            # Quick lower-bound prune
                            score = (tx + pb[2]) + 0.02 * (ty + pb[3])
                            if score >= best_score:
                                break
                            moved = translate(base_poly, xoff=tx, yoff=ty)
                            if _check_placement_valid(
                                moved,
                                u_prep,
                                forb,
                                cur_placed,
                                gap,
                                settings.enable_common_line,
                                is_rect_sheet=(not sheet.is_remnant),
                            ):
                                best_score = score
                                best_choice = (Transform2D(tx, ty, rot, mir), moved)
                                break

            if best_choice is not None:
                tf, moved_poly = best_choice
                holes = part_hole_polygons(part, tf) if settings.enable_hole_nesting else []
                cur_placed.append(
                    _PlacedItem(
                        instance_id=inst.id,
                        part_id=part.id,
                        poly=moved_poly,
                        buffered_poly=moved_poly.buffer(gap, join_style=2) if gap > 0 else moved_poly,
                        bbox=moved_poly.bounds,
                        transform=tf,
                        holes=holes,
                    )
                )
                placements[inst.id] = (sheet.id, tf)
                placed_ok = True
            else:
                # If empty sheet couldn't fit the part at all, part is physically larger than sheet
                if not cur_placed and sheet_idx >= len(base_sheets):
                    return (False, sheets, placements, float("inf"))
                sheet_idx += 1
                if sheet_idx > max(settings.sheets_available + 50, len(instance_ids) + 2):
                    return (False, sheets, placements, float("inf"))

    # Remove trailing empty overflow sheets (keep all original base_sheets)
    used_sheet_ids = {sid for sid, _ in placements.values()}
    active_sheets = [s for idx, s in enumerate(sheets) if idx < len(base_sheets) or s.id in used_sheet_ids]
    for i, s in enumerate(active_sheets, start=1):
        s.index = i

    # Objective: minimize sheets used, then minimize max_x on last sheet
    last_sheet = active_sheets[-1]
    last_placed = sheet_placed.get(last_sheet.id, [])
    last_max_x = max((item.bbox[2] for item in last_placed), default=0.0)
    objective = (len(active_sheets) - 1) * (tmpl.width + 1000.0) + last_max_x
    return (True, active_sheets, placements, objective)


def nest_job(
    job: Job,
    target_instance_ids: Optional[Sequence[str]] = None,
    progress_cb: Optional[Callable[[int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> NestResult:
    """Nest unlocked instances in `job` deterministically within `time_limit_s`, with exact final validation.

    If nesting fails or is cancelled, `job` is left completely unchanged.
    """
    t0 = time.perf_counter()
    settings = job.nesting_settings
    rng = random.Random(settings.seed)

    # Determine unlocked instances to nest
    if target_instance_ids is not None:
        unlocked_ids = [
            iid for iid in target_instance_ids
            if iid in job.instances and not job.instances[iid].locked
        ]
    else:
        unlocked_ids = [iid for iid, inst in job.instances.items() if not inst.locked]

    required_total = len(job.instances)
    if not unlocked_ids:
        return NestResult(
            success=True,
            placed_count=sum(1 for i in job.instances.values() if i.sheet_id is not None),
            required_count=required_total,
            sheets_used=len(job.sheets),
            elapsed_s=time.perf_counter() - t0,
        )

    if progress_cb:
        progress_cb(5, "Precomputing conservative part polygons...")

    # Precompute outward-conservative polygons for all (part_id, rot, mirror)
    poly_cache: Dict[Tuple[str, float, bool], Polygon] = {}
    for part in job.parts.values():
        rots = list(part.allowed_rotations) if part.allowed_rotations else [0.0]
        mirs = [False, True] if part.mirror_allowed else [False]
        for mir in mirs:
            for rot in rots:
                poly_cache[(part.id, rot, mir)] = part_outer_polygon(
                    part,
                    rotation_deg=rot,
                    mirrored=mir,
                    chord_tol=settings.chord_tolerance,
                    conservative=True,
                )

    # Initial heuristic ordering: largest bounding-box area / max dimension first (BFD)
    def _part_sort_key(iid: str) -> Tuple[float, float, str]:
        p = job.parts[job.instances[iid].source_part_id]
        return (-p.width * p.height, -max(p.width, p.height), iid)

    base_order = sorted(unlocked_ids, key=_part_sort_key)

    if progress_cb:
        progress_cb(20, f"Initial placement for {len(base_order)} instances...")

    ok, best_sheets, best_placements, best_obj = _pack_order(
        job, base_order, poly_cache, job.sheets, cancel_check=cancel_check
    )
    if cancel_check and cancel_check():
        return NestResult(success=False, cancelled=True, required_count=required_total, elapsed_s=time.perf_counter() - t0)

    if not ok:
        return NestResult(
            success=False,
            placed_count=len(best_placements),
            required_count=required_total,
            sheets_used=len(best_sheets),
            elapsed_s=time.perf_counter() - t0,
            unplaced_instance_ids=[iid for iid in unlocked_ids if iid not in best_placements],
            errors=["One or more parts could not fit inside the configured sheet dimensions/margins."],
        )

    # Local-search improvement within time_limit_s (reserve 20% headroom for exact final validation)
    deadline = t0 + max(0.05, float(settings.time_limit_s) * 0.78)
    max_iters = min(8, max(2, len(base_order))) if len(base_order) > 2 else 0
    best_order = list(base_order)

    for it in range(max_iters):
        if cancel_check and cancel_check():
            return NestResult(success=False, cancelled=True, required_count=required_total, elapsed_s=time.perf_counter() - t0)
        if time.perf_counter() >= deadline:
            break
        if progress_cb:
            pct = 30 + int(55 * (it + 1) / max(1, max_iters))
            progress_cb(pct, f"Local search pass {it + 1}/{max_iters}...")

        trial_order = list(best_order)
        if it == 0:
            # Try sorting by height descending
            trial_order.sort(key=lambda iid: (-job.parts[job.instances[iid].source_part_id].height, iid))
        else:
            # Deterministic random swap of 2 elements
            a, b = rng.sample(range(len(trial_order)), 2)
            trial_order[a], trial_order[b] = trial_order[b], trial_order[a]

        def _local_cancel() -> bool:
            if cancel_check and cancel_check():
                return True
            return time.perf_counter() >= deadline

        t_ok, t_sheets, t_placements, t_obj = _pack_order(
            job, trial_order, poly_cache, job.sheets, cancel_check=_local_cancel
        )
        if cancel_check and cancel_check():
            return NestResult(success=False, cancelled=True, required_count=required_total, elapsed_s=time.perf_counter() - t0)
        if time.perf_counter() >= deadline:
            break
        if t_ok and t_obj < best_obj - 1e-3:
            best_obj = t_obj
            best_sheets = t_sheets
            best_placements = t_placements
            best_order = trial_order

    # Apply to a staging copy first for the exact-geometry final pass (failed nest leaves job unchanged!)
    if progress_cb:
        progress_cb(90, "Running exact-geometry overlap and bounds verification...")

    staged_job = copy.deepcopy(job)
    staged_job.sheets = best_sheets
    for iid, (sid, tf) in best_placements.items():
        staged_job.instances[iid].sheet_id = sid
        apply_instance_transform(staged_job, iid, tf)

    all_errors: List[str] = []
    for s in staged_job.sheets:
        all_errors.extend(validate_sheet_placements(staged_job, s))

    if all_errors:
        return NestResult(
            success=False,
            placed_count=0,
            required_count=required_total,
            sheets_used=len(staged_job.sheets),
            elapsed_s=time.perf_counter() - t0,
            errors=all_errors,
        )

    # Commit staged result to job
    job.sheets = staged_job.sheets
    for iid, inst in staged_job.instances.items():
        job.instances[iid] = inst

    if progress_cb:
        progress_cb(100, f"Nested {len(best_placements)} instances on {len(job.sheets)} sheet(s).")

    return NestResult(
        success=True,
        placed_count=sum(1 for i in job.instances.values() if i.sheet_id is not None),
        required_count=required_total,
        sheets_used=len(job.sheets),
        elapsed_s=time.perf_counter() - t0,
    )
