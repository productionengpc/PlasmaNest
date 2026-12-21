"""DXF sheet exporter enforcing the per-instance layer contract, NESTAPP XDATA, and manifest output."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import ezdxf
from ezdxf import colors as dxf_colors

from core.geometry import (
    ArcSeg,
    CircleSeg,
    EllipseSeg,
    LineSeg,
    Point2D,
    Primitive,
    SplineSeg,
    primitives_bbox,
)
from core.layers import GLOBAL_LAYERS, sanitize_job_layer_names, sanitize_part_name
from core.models import (
    ContourRole,
    GeometryState,
    Job,
    LeadKind,
    PartInstance,
    Sheet,
)
from core.plasma.sequence import order_instance_contours_for_cutting

NESTAPP_ID = "NESTAPP"


@dataclass
class SheetExportResult:
    sheet_index: int
    dxf_path: Path
    manifest_path: Path
    geometry_state: GeometryState
    manifest: Dict[str, Any]


def _arc_bulge(arc: ArcSeg) -> float:
    sweep_deg = arc.sweep_deg() if callable(arc.sweep_deg) else arc.sweep_deg
    sweep_rad = math.radians(sweep_deg)
    return math.tan(sweep_rad * 0.25) * (1.0 if arc.ccw else -1.0)


def _split_contour_at_attach(primitives: Sequence[Primitive], attach: Point2D) -> List[Primitive]:
    """Reorder and split a closed contour so it starts and ends at `attach`."""
    if not primitives:
        return []
    if len(primitives) == 1 and isinstance(primitives[0], CircleSeg):
        c = primitives[0]
        a0 = math.degrees(math.atan2(attach.y - c.center.y, attach.x - c.center.x)) % 360.0
        a1 = (a0 + 180.0) % 360.0
        return [
            ArcSeg(c.center, c.radius, a0, a1, ccw=c.ccw),
            ArcSeg(c.center, c.radius, a1, a0, ccw=c.ccw),
        ]

    # Find primitive closest to attach
    best_idx = 0
    best_dist = float("inf")
    for i, prim in enumerate(primitives):
        if isinstance(prim, LineSeg):
            dx, dy = prim.end.x - prim.start.x, prim.end.y - prim.start.y
            L2 = dx * dx + dy * dy
            t = max(0.0, min(1.0, ((attach.x - prim.start.x) * dx + (attach.y - prim.start.y) * dy) / L2)) if L2 > 1e-12 else 0.0
            proj = Point2D(prim.start.x + dx * t, prim.start.y + dy * t)
            d = attach.distance_to(proj)
        elif isinstance(prim, ArcSeg):
            d = abs(attach.distance_to(prim.center) - prim.radius)
        else:
            d = min(attach.distance_to(prim.start_point()), attach.distance_to(prim.end_point()))
        if d < best_dist:
            best_dist = d
            best_idx = i

    target = primitives[best_idx]
    part1: List[Primitive] = []
    part2: List[Primitive] = []

    if isinstance(target, LineSeg):
        if target.start.distance_to(attach) > 1e-4:
            part1.append(LineSeg(target.start, attach))
        if attach.distance_to(target.end) > 1e-4:
            part2.append(LineSeg(attach, target.end))
    elif isinstance(target, ArcSeg):
        ang = math.degrees(math.atan2(attach.y - target.center.y, attach.x - target.center.x)) % 360.0
        if target.start_point().distance_to(attach) > 1e-4:
            part1.append(ArcSeg(target.center, target.radius, target.start_angle_deg, ang, ccw=target.ccw))
        if attach.distance_to(target.end_point()) > 1e-4:
            part2.append(ArcSeg(target.center, target.radius, ang, target.end_angle_deg, ccw=target.ccw))
    else:
        part2.append(target)

    return part2 + list(primitives[best_idx + 1 :]) + list(primitives[:best_idx]) + part1


def _add_contour_to_msp(
    msp,
    primitives: Sequence[Primitive],
    closed: bool,
    layer_name: str,
    force_polyline_circles: bool = False,
) -> List:
    """Export a contour as joined LWPOLYLINE(s) with exact arc bulges (or CIRCLE/ELLIPSE/SPLINE when needed).

    Grouping contiguous LineSeg/ArcSeg chains into LWPOLYLINE guarantees zero disjoint segments in AutoCAD/ProNest.
    """
    if not primitives:
        return []

    # Single exact circle -> native DXF CIRCLE unless polyline mode requested
    if len(primitives) == 1 and isinstance(primitives[0], CircleSeg):
        c = primitives[0]
        if c.radius <= 1e-6:
            return []
        if not force_polyline_circles:
            ent = _add_primitive_to_msp(msp, c, layer_name)
            return [ent] if ent is not None else []
        p0 = Point2D(c.center.x + c.radius, c.center.y)
        p1 = Point2D(c.center.x - c.radius, c.center.y)
        b = 1.0 if c.ccw else -1.0
        return [msp.add_lwpolyline([(p0.x, p0.y, b), (p1.x, p1.y, b)], format="xyb", close=True, dxfattribs={"layer": layer_name})]

    entities = []
    # Split primitives into contiguous runs of (LineSeg | ArcSeg) vs standalone curves (Ellipse/Spline/Circle)
    run: List[Primitive] = []

    def _flush_run(seg_run: List[Primitive], is_closed_contour: bool) -> None:
        if not seg_run:
            return
        # Check if this run itself forms a closed loop
        loop_closed = is_closed_contour and (
            seg_run[0].start_point().distance_to(seg_run[-1].end_point()) <= 0.05
        )
        pts: List[Tuple[float, float, float]] = []
        for seg in seg_run:
            s = seg.start_point()
            if isinstance(seg, ArcSeg):
                sweep_deg = seg.sweep_deg() if callable(seg.sweep_deg) else seg.sweep_deg
                if sweep_deg >= 359.5:
                    # Full circle arc -> split into two 180-deg semicircles
                    mid = seg.point_at(0.5) if hasattr(seg, "point_at") else Point2D(
                        seg.center.x - (s.x - seg.center.x), seg.center.y - (s.y - seg.center.y)
                    )
                    b_half = 1.0 if seg.ccw else -1.0
                    pts.append((s.x, s.y, b_half))
                    pts.append((mid.x, mid.y, b_half))
                else:
                    pts.append((s.x, s.y, _arc_bulge(seg)))
            else:
                pts.append((s.x, s.y, 0.0))
        if not loop_closed:
            e = seg_run[-1].end_point()
            pts.append((e.x, e.y, 0.0))
        if len(pts) >= 2:
            ent = msp.add_lwpolyline(pts, format="xyb", close=loop_closed, dxfattribs={"layer": layer_name})
            entities.append(ent)

    for prim in primitives:
        if isinstance(prim, (LineSeg, ArcSeg)):
            if run and run[-1].end_point().distance_to(prim.start_point()) > 0.05:
                # Gap (e.g. intentional microjoint) -> flush previous open chain and start new chain
                _flush_run(run, is_closed_contour=False)
                run = [prim]
            else:
                run.append(prim)
        else:
            _flush_run(run, is_closed_contour=False)
            run = []
            ent = _add_primitive_to_msp(msp, prim, layer_name)
            if ent is not None:
                entities.append(ent)

    if run:
        only_run = len(entities) == 0
        _flush_run(run, is_closed_contour=(closed and only_run))

    return entities


def _add_primitive_to_msp(msp, prim: Primitive, layer_name: str):
    """Write an exact curve primitive to DXF modelspace with strict AutoCAD validity guards."""
    attribs = {"layer": layer_name}
    if isinstance(prim, LineSeg):
        if prim.start.distance_to(prim.end) <= 1e-7:
            return None
        return msp.add_line((prim.start.x, prim.start.y), (prim.end.x, prim.end.y), dxfattribs=attribs)
    if isinstance(prim, CircleSeg):
        if prim.radius <= 1e-6:
            return None
        return msp.add_circle((prim.center.x, prim.center.y), radius=prim.radius, dxfattribs=attribs)
    if isinstance(prim, ArcSeg):
        if prim.radius <= 1e-6:
            return None
        sweep = prim.sweep_deg() if callable(prim.sweep_deg) else prim.sweep_deg
        if sweep <= 1e-5:
            return None
        if sweep >= 359.999:
            return msp.add_circle((prim.center.x, prim.center.y), radius=prim.radius, dxfattribs=attribs)
        # DXF ARC is always CCW from start_angle to end_angle
        if prim.ccw:
            sa, ea = prim.start_angle_deg % 360.0, prim.end_angle_deg % 360.0
        else:
            sa, ea = prim.end_angle_deg % 360.0, prim.start_angle_deg % 360.0
        if abs((ea - sa) % 360.0) <= 1e-5:
            return msp.add_circle((prim.center.x, prim.center.y), radius=prim.radius, dxfattribs=attribs)
        return msp.add_arc(
            (prim.center.x, prim.center.y),
            radius=prim.radius,
            start_angle=sa,
            end_angle=ea,
            dxfattribs=attribs,
        )
    if isinstance(prim, EllipseSeg):
        two_pi = 2.0 * math.pi
        mx, my = float(prim.major_axis.x), float(prim.major_axis.y)
        maj_len = math.hypot(mx, my)
        ratio = float(prim.ratio)
        if maj_len <= 1e-6 or ratio <= 1e-6:
            return None
        # AutoCAD requires 0 < ratio <= 1.0 (major axis must be >= minor axis)
        if ratio > 1.0:
            # Swap major/minor axes by rotating +90 deg and inverting ratio
            mx, my = -my * ratio, mx * ratio
            ratio = 1.0 / ratio
            # Parameter shifts by -pi/2 when swapping major/minor axes
            sp_raw = prim.start_param - math.pi * 0.5
            ep_raw = prim.end_param - math.pi * 0.5
        else:
            sp_raw = prim.start_param
            ep_raw = prim.end_param

        # DXF ELLIPSE is ALWAYS CCW from start_param to end_param!
        sweep = prim._sweep()
        if sweep >= two_pi - 1e-5:
            sp, ep = 0.0, two_pi
        elif sweep <= 1e-5:
            return None
        else:
            if prim.ccw:
                sp = sp_raw % two_pi
            else:
                sp = ep_raw % two_pi
            ep = sp + sweep
            # Keep within [0, 2*pi] when possible, or sp < ep <= sp + 2*pi (valid in AutoCAD)
            if ep > two_pi and abs(ep - two_pi) < 1e-6:
                ep = two_pi
            if abs(ep - sp) <= 1e-5:
                return None

        return msp.add_ellipse(
            center=(prim.center.x, prim.center.y, 0.0),
            major_axis=(mx, my, 0.0),
            ratio=min(1.0, max(1e-6, ratio)),
            start_param=sp,
            end_param=ep,
            dxfattribs=attribs,
        )
    if isinstance(prim, SplineSeg):
        if len(prim.control_points) < 2:
            return None
        deg = max(1, min(int(prim.degree), len(prim.control_points) - 1))
        sp = msp.add_open_spline(
            control_points=[(p.x, p.y, 0.0) for p in prim.control_points],
            degree=deg,
            dxfattribs=attribs,
        )
        if prim.knots and len(prim.knots) == len(prim.control_points) + deg + 1:
            if all(prim.knots[i] <= prim.knots[i + 1] + 1e-12 for i in range(len(prim.knots) - 1)):
                sp.knots = list(prim.knots)
        if prim.weights and len(prim.weights) == len(prim.control_points):
            if all(w > 0.0 for w in prim.weights):
                sp.weights = list(prim.weights)
        return sp
    raise TypeError(f"Unsupported primitive for DXF export: {type(prim)}")


def _attach_nestapp_xdata(
    entity,
    instance_id: str,
    contour_id: str,
    role: str,
    shared_instance_ids: Optional[Sequence[str]] = None,
) -> None:
    tags = [
        (1000, f"instance_id={instance_id}"),
        (1000, f"contour_id={contour_id}"),
        (1000, f"role={role}"),
    ]
    if shared_instance_ids:
        tags.append((1000, f"shared_instances={','.join(shared_instance_ids)}"))
    entity.set_xdata(NESTAPP_ID, tags)


def _draw_global_layers(
    msp,
    sheet: Sheet,
    job: Job,
    include_rapids: bool = False,
    include_sheet: bool = True,
    include_margin: bool = True,
) -> None:
    # _SHEET
    if include_sheet:
        if sheet.is_remnant and len(sheet.remnant_polygon) >= 3:
            msp.add_lwpolyline(sheet.remnant_polygon, close=True, dxfattribs={"layer": "_SHEET"})
        else:
            msp.add_lwpolyline(
                [(0, 0), (sheet.width, 0), (sheet.width, sheet.height), (0, sheet.height)],
                close=True,
                dxfattribs={"layer": "_SHEET"},
            )

    # _MARGIN
    if include_margin:
        m = sheet.edge_margin
        if not sheet.is_remnant and sheet.width > 2 * m and sheet.height > 2 * m:
            msp.add_lwpolyline(
                [(m, m), (sheet.width - m, m), (sheet.width - m, sheet.height - m), (m, sheet.height - m)],
                close=True,
                dxfattribs={"layer": "_MARGIN"},
            )

    # _KEEPOUT and _DEFECT
    for z, lname in [(z, "_KEEPOUT") for z in sheet.keepout_zones] + [(z, "_DEFECT") for z in sheet.defect_zones]:
        p = z.params
        if z.shape == "rect":
            x, y, w, h = p.get("x", 0), p.get("y", 0), p.get("w", 0), p.get("h", 0)
            msp.add_lwpolyline([(x, y), (x + w, y), (x + w, y + h), (x, y + h)], close=True, dxfattribs={"layer": lname})
        elif z.shape == "circle":
            msp.add_circle((p.get("cx", 0), p.get("cy", 0)), radius=p.get("r", 0), dxfattribs={"layer": lname})
        elif z.shape == "polygon" and len(p.get("points", [])) >= 3:
            msp.add_lwpolyline(p["points"], close=True, dxfattribs={"layer": lname})

    # _LABELS and _MARKING
    for inst in job.instances_on_sheet(sheet.id):
        layer = job.layers.get(inst.layer_id)
        part = job.parts.get(inst.source_part_id)
        prims = [pr for c in inst.contours for pr in c.primitives]
        if not prims:
            continue
        bx0, by0, bx1, by1 = primitives_bbox(prims)
        cx, cy = (bx0 + bx1) * 0.5, (by0 + by1) * 0.5
        label_text = layer.name if layer else f"INST_{inst.instance_number}"
        msp.add_text(label_text, dxfattribs={"layer": "_LABELS", "height": 3.5, "insert": (cx, cy)})

        if job.nesting_settings.enable_marking and part and part.marking_text:
            msp.add_text(part.marking_text, dxfattribs={"layer": "_MARKING", "height": 4.0, "insert": (cx, cy - 5.0)})


def export_sheet_dxf(
    job: Job,
    sheet: Sheet,
    output_dir: str | Path,
    geometry_state: GeometryState = GeometryState.CUTTING,
    include_rapids: bool = False,
    file_prefix: Optional[str] = None,
    join_leads_into_polyline: bool = False,
    include_sheet: bool = True,
    include_margin: bool = True,
) -> SheetExportResult:
    """Export one sheet to `<prefix>_sheet<N>.dxf` and `<prefix>_sheet<N>.manifest.json`."""
    if not isinstance(geometry_state, GeometryState):
        geometry_state = GeometryState(str(geometry_state))
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_prefix = (file_prefix or job.name or "Job").strip()
    if raw_prefix.lower().endswith(".dxf"):
        raw_prefix = raw_prefix[:-4]
    safe_job = sanitize_part_name(raw_prefix or "Job")
    dxf_path = out_dir / f"{safe_job}_sheet{sheet.index}.dxf"
    manifest_path = out_dir / f"{safe_job}_sheet{sheet.index}.manifest.json"

    # Ensure all per-instance layer names are AutoCAD-safe (even from legacy .nestjob files)
    sanitize_job_layer_names(job)

    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # mm
    doc.header["$EXTNAMES"] = 1  # allow extended AutoCAD symbol table names (up to 255 chars)
    if NESTAPP_ID not in doc.appids:
        doc.appids.add(NESTAPP_ID)

    # Create global "_" layers with muted engineering colors
    global_colors = {
        "_SHEET": (180, 190, 200),
        "_MARGIN": (110, 130, 150),
        "_KEEPOUT": (230, 140, 40),
        "_DEFECT": (230, 60, 60),
        "_LABELS": (200, 200, 200),
        "_MARKING": (180, 120, 255),
        "_DIMS": (150, 180, 150),
        "_RAPIDS": (240, 210, 60),
    }
    for gname in GLOBAL_LAYERS:
        if gname == "_SHEET" and not include_sheet:
            continue
        if gname == "_MARGIN" and not include_margin:
            continue
        gl = doc.layers.add(gname)
        gl.rgb = global_colors.get(gname, (180, 180, 180))

    msp = doc.modelspace()
    _draw_global_layers(
        msp,
        sheet,
        job,
        include_rapids=include_rapids,
        include_sheet=include_sheet,
        include_margin=include_margin,
    )

    # Build lookup of common-line shared references by (instance_id, contour_id)
    shared_map: Dict[Tuple[str, str], List[str]] = {}
    for inst in job.instances_on_sheet(sheet.id):
        for op in inst.cut_ops:
            if op.common_line_other_instance_ids:
                shared_map[(inst.id, op.contour_id)] = list(op.common_line_other_instance_ids)

    manifest_instances: List[Dict[str, Any]] = []
    common_line_records: List[Dict[str, Any]] = []

    # Order instances on the sheet in cut-sequence order (Part 1 -> Part 2 -> ...)
    def _inst_sort_key(inst: PartInstance):
        seqs = [op.sequence_number for op in inst.cut_ops]
        return (min(seqs) if seqs else 10**9, inst.transform.x, inst.transform.y, inst.id)

    ordered_insts = sorted(job.instances_on_sheet(sheet.id), key=_inst_sort_key)

    for inst in ordered_insts:
        layer_info = job.layers[inst.layer_id]
        part = job.parts[inst.source_part_id]

        # Create per-instance layer with exact color, visible (on/off), and lock flag
        dxf_layer = doc.layers.add(layer_info.name)
        dxf_layer.rgb = tuple(int(c) for c in layer_info.color_rgb)
        if layer_info.visible:
            dxf_layer.on()
        else:
            dxf_layer.off()
        if layer_info.locked:
            dxf_layer.lock()
        else:
            dxf_layer.unlock()

        # Select contours based on explicit geometry_state and ALWAYS emit INTERNAL holes before EXTERNAL outer contour
        if geometry_state == GeometryState.CUTTING and inst.kerf_contours:
            raw_contours = list(inst.kerf_contours)
        else:
            raw_contours = list(inst.contours)
        contours = order_instance_contours_for_cutting(inst, raw_contours)

        profile_count = 0
        lead_in_count = 0
        lead_out_count = 0
        profile_prims: List[Primitive] = []

        if join_leads_into_polyline and geometry_state == GeometryState.CUTTING:
            # Join lead-in + contour (outer, hole, slot) + lead-out into ONE continuous LWPOLYLINE per contour
            for c in contours:
                shared_ids = shared_map.get((inst.id, c.id), [])
                if shared_ids:
                    common_line_records.append(
                        {
                            "owner_instance_id": inst.id,
                            "layer": layer_info.name,
                            "contour_id": c.id,
                            "shared_instance_ids": shared_ids,
                        }
                    )
                li = next((l for l in inst.leads if l.contour_id == c.id and l.kind == LeadKind.IN), None)
                lo = next((l for l in inst.leads if l.contour_id == c.id and l.kind == LeadKind.OUT), None)

                if c.closed and li and li.attach_point is not None and li.primitives:
                    # Only split & join if contour has no microjoint gaps
                    has_gap = any(
                        c.primitives[k].end_point().distance_to(c.primitives[k + 1].start_point()) > 0.05
                        for k in range(len(c.primitives) - 1)
                    )
                    if not has_gap:
                        reordered = _split_contour_at_attach(c.primitives, li.attach_point)
                        chain: List[Primitive] = list(li.primitives) + reordered
                        if lo and lo.primitives:
                            chain.extend(lo.primitives)
                        ents = _add_contour_to_msp(msp, chain, closed=False, layer_name=layer_info.name, force_polyline_circles=True)
                        for ent in ents:
                            _attach_nestapp_xdata(ent, inst.id, c.id, "profile", shared_ids or None)
                            profile_count += 1
                        profile_prims.extend(chain)
                        continue

                # Fallback (no lead, open contour, or microjointed contour): export contour as LWPOLYLINE + separate leads
                ents = _add_contour_to_msp(msp, c.primitives, c.closed, layer_info.name, force_polyline_circles=True)
                for ent in ents:
                    _attach_nestapp_xdata(ent, inst.id, c.id, "profile", shared_ids or None)
                    profile_count += 1
                profile_prims.extend(c.primitives)
                if li:
                    for prim in li.primitives:
                        ent = _add_primitive_to_msp(msp, prim, layer_info.name)
                        if ent is not None:
                            _attach_nestapp_xdata(ent, inst.id, li.contour_id, "lead_in")
                            lead_in_count += 1
                if lo:
                    for prim in lo.primitives:
                        ent = _add_primitive_to_msp(msp, prim, layer_info.name)
                        if ent is not None:
                            _attach_nestapp_xdata(ent, inst.id, lo.contour_id, "lead_out")
                            lead_out_count += 1
        else:
            for c in contours:
                shared_ids = shared_map.get((inst.id, c.id), [])
                if shared_ids:
                    common_line_records.append(
                        {
                            "owner_instance_id": inst.id,
                            "layer": layer_info.name,
                            "contour_id": c.id,
                            "shared_instance_ids": shared_ids,
                        }
                    )
                if geometry_state == GeometryState.CUTTING:
                    # Emit lead-in -> profile -> lead-out in cut order per contour (internal first, then external)
                    for lead in inst.leads:
                        if lead.contour_id == c.id and lead.kind == LeadKind.IN:
                            for prim in lead.primitives:
                                ent = _add_primitive_to_msp(msp, prim, layer_info.name)
                                if ent is not None:
                                    _attach_nestapp_xdata(ent, inst.id, lead.contour_id, "lead_in")
                                    lead_in_count += 1
                ents = _add_contour_to_msp(msp, c.primitives, c.closed, layer_info.name, force_polyline_circles=False)
                for ent in ents:
                    _attach_nestapp_xdata(ent, inst.id, c.id, "profile", shared_ids or None)
                    profile_count += 1
                profile_prims.extend(c.primitives)
                if geometry_state == GeometryState.CUTTING:
                    for lead in inst.leads:
                        if lead.contour_id == c.id and lead.kind == LeadKind.OUT:
                            for prim in lead.primitives:
                                ent = _add_primitive_to_msp(msp, prim, layer_info.name)
                                if ent is not None:
                                    _attach_nestapp_xdata(ent, inst.id, lead.contour_id, "lead_out")
                                    lead_out_count += 1

        exp_bbox = [float(v) for v in primitives_bbox(profile_prims)] if profile_prims else [0.0, 0.0, 0.0, 0.0]
        manifest_instances.append(
            {
                "instance_id": str(inst.id),
                "source_part_id": str(inst.source_part_id),
                "part_name": str(part.name),
                "instance_number": int(inst.instance_number),
                "layer": str(layer_info.name),
                "visible": bool(layer_info.visible),
                "locked": bool(layer_info.locked),
                "color_rgb": [int(c) for c in layer_info.color_rgb],
                "entity_counts": {
                    "profile": int(profile_count),
                    "lead_in": int(lead_in_count),
                    "lead_out": int(lead_out_count),
                },
                "expected_profile_bbox": exp_bbox,
            }
        )

    doc.saveas(str(dxf_path))

    manifest = {
        "schema_version": 1,
        "drawing_type": "cutting_preparation_dxf_not_nc_code",
        "job_name": str(job.name),
        "sheet_id": str(sheet.id),
        "sheet_index": int(sheet.index),
        "sheet_size_mm": [float(sheet.width), float(sheet.height)],
        "geometry_state": str(geometry_state.value),
        "include_sheet": bool(include_sheet),
        "include_margin": bool(include_margin),
        "dxf_file": str(dxf_path.name),
        "instances": manifest_instances,
        "common_line_segments": common_line_records,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    return SheetExportResult(
        sheet_index=sheet.index,
        dxf_path=dxf_path,
        manifest_path=manifest_path,
        geometry_state=geometry_state,
        manifest=manifest,
    )

