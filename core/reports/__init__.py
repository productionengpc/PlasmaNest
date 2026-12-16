"""Job and per-sheet CSV and PDF report generator (strictly Qt-free; never implies NC code)."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from core.models import Job, Sheet

DISCLAIMER = "Cutting-preparation report only — exported DXF is NOT machine-ready NC code."


@dataclass
class SheetReportData:
    sheet_index: int
    sheet_id: str
    width_mm: float
    height_mm: float
    sheet_area_mm2: float
    parts_net_area_mm2: float
    utilization_pct: float
    instance_count: int
    cut_length_mm: float
    pierce_count: int
    estimated_time_str: str
    warnings: List[str] = field(default_factory=list)


@dataclass
class PartQuantityRow:
    part_id: str
    part_name: str
    required: int
    nested: int
    material: str
    thickness: float


@dataclass
class JobReportData:
    job_name: str
    sheet_count: int
    total_required: int
    total_nested: int
    total_cut_length_mm: float
    overall_utilization_pct: float
    estimated_time_str: str
    part_rows: List[PartQuantityRow]
    sheets: List[SheetReportData]
    warnings: List[str]


def _format_cut_time(cut_length_mm: float, pierce_count: int, speed_mm_min: Optional[float], pierce_delay_s: Optional[float]) -> str:
    """Cutting time appears ONLY when BOTH speed and pierce delay are configured; otherwise 'not available'."""
    if speed_mm_min is None or pierce_delay_s is None or speed_mm_min <= 0 or pierce_delay_s < 0:
        return "not available"
    cut_s = (cut_length_mm / speed_mm_min) * 60.0
    total_s = cut_s + pierce_count * pierce_delay_s
    mins = int(total_s // 60)
    secs = total_s - mins * 60
    return f"{mins}m {secs:.1f}s ({total_s:.1f} s)"


def build_job_report(job: Job) -> JobReportData:
    profile = job.machine_profile
    part_rows: List[PartQuantityRow] = []
    all_warnings: List[str] = []

    for part in job.parts.values():
        nested_cnt = sum(
            1 for inst in job.instances.values()
            if inst.source_part_id == part.id and inst.sheet_id is not None
        )
        part_rows.append(
            PartQuantityRow(
                part_id=part.id,
                part_name=part.name,
                required=part.quantity,
                nested=nested_cnt,
                material=part.material,
                thickness=part.thickness,
            )
        )
        for iss in part.validation_issues:
            all_warnings.append(f"Part {part.name}: {iss.message}")

    sheet_reports: List[SheetReportData] = []
    total_sheet_area = 0.0
    total_parts_area = 0.0
    total_cut_length = 0.0
    total_pierces = 0

    for sheet in job.sheets:
        insts = job.instances_on_sheet(sheet.id)
        s_area = max(1e-6, sheet.width * sheet.height)
        p_area = sum(job.parts[i.source_part_id].net_area for i in insts if i.source_part_id in job.parts)
        util = min(100.0, (p_area / s_area) * 100.0)

        cut_len = 0.0
        pierces = 0
        s_warns: List[str] = []
        for inst in insts:
            contours = inst.kerf_contours if inst.kerf_contours else inst.contours
            for c in contours:
                cut_len += c.perimeter
                pierces += 1
                if c.flagged_no_lead:
                    msg = f"Instance {inst.id} contour {c.id}: {c.no_lead_reason}"
                    s_warns.append(msg)
                    all_warnings.append(msg)
            for l in inst.leads:
                cut_len += sum(p.length for p in l.primitives)
            for err in inst.kerf_errors:
                s_warns.append(err.message)
                all_warnings.append(err.message)

        time_str = _format_cut_time(cut_len, pierces, profile.cut_speed_mm_min, profile.pierce_delay_s)
        sheet_reports.append(
            SheetReportData(
                sheet_index=sheet.index,
                sheet_id=sheet.id,
                width_mm=sheet.width,
                height_mm=sheet.height,
                sheet_area_mm2=s_area,
                parts_net_area_mm2=p_area,
                utilization_pct=util,
                instance_count=len(insts),
                cut_length_mm=cut_len,
                pierce_count=pierces,
                estimated_time_str=time_str,
                warnings=s_warns,
            )
        )
        total_sheet_area += s_area
        total_parts_area += p_area
        total_cut_length += cut_len
        total_pierces += pierces

    overall_util = (total_parts_area / total_sheet_area * 100.0) if total_sheet_area > 0 else 0.0
    total_time_str = _format_cut_time(total_cut_length, total_pierces, profile.cut_speed_mm_min, profile.pierce_delay_s)

    return JobReportData(
        job_name=job.name,
        sheet_count=len(job.sheets),
        total_required=sum(r.required for r in part_rows),
        total_nested=sum(r.nested for r in part_rows),
        total_cut_length_mm=total_cut_length,
        overall_utilization_pct=overall_util,
        estimated_time_str=total_time_str,
        part_rows=part_rows,
        sheets=sheet_reports,
        warnings=all_warnings,
    )


def export_report_csv(report: JobReportData, path: str | Path) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["Notice", DISCLAIMER])
        w.writerow(["Job Name", report.job_name])
        w.writerow(["Sheets", report.sheet_count])
        w.writerow(["Required Instances", report.total_required])
        w.writerow(["Nested Instances", report.total_nested])
        w.writerow(["Overall Utilization (%)", f"{report.overall_utilization_pct:.2f}"])
        w.writerow(["Total Cut Length (mm)", f"{report.total_cut_length_mm:.2f}"])
        w.writerow(["Estimated Cutting Time", report.estimated_time_str])
        w.writerow([])

        w.writerow(["Part Name", "Required", "Nested", "Material", "Thickness (mm)"])
        for r in report.part_rows:
            w.writerow([r.part_name, r.required, r.nested, r.material, f"{r.thickness:.2f}"])
        w.writerow([])

        w.writerow(["Sheet", "Size (mm)", "Instances", "Net Area (mm2)", "Utilization (%)", "Cut Length (mm)", "Pierces", "Cutting Time", "Warnings"])
        for s in report.sheets:
            w.writerow([
                s.sheet_index,
                f"{s.width_mm:.0f}x{s.height_mm:.0f}",
                s.instance_count,
                f"{s.parts_net_area_mm2:.1f}",
                f"{s.utilization_pct:.2f}",
                f"{s.cut_length_mm:.2f}",
                s.pierce_count,
                s.estimated_time_str,
                len(s.warnings),
            ])
    return out


def _draw_primitives_box(c: canvas.Canvas, primitives_groups, x: float, y: float, w: float, h: float, colors=None) -> None:
    """Draw scaled 2D vector geometry inside a (x, y, w, h) box on a reportlab Canvas."""
    from core.geometry import sample_primitives

    all_pts = []
    sampled_groups = []
    for idx, prims in enumerate(primitives_groups):
        pts = sample_primitives(prims, chord_tol=0.2)
        if len(pts) >= 2:
            sampled_groups.append((idx, pts))
            all_pts.extend(pts)

    # Border box
    c.setStrokeColorRGB(0.75, 0.78, 0.82)
    c.setLineWidth(0.5)
    c.rect(x, y, w, h, stroke=1, fill=0)

    if not all_pts:
        return

    min_x = min(p.x for p in all_pts)
    max_x = max(p.x for p in all_pts)
    min_y = min(p.y for p in all_pts)
    max_y = max(p.y for p in all_pts)
    bw = max(1e-3, max_x - min_x)
    bh = max(1e-3, max_y - min_y)

    pad = 5.0
    scale = min((w - 2 * pad) / bw, (h - 2 * pad) / bh)
    ox = x + (w - bw * scale) * 0.5 - min_x * scale
    oy = y + (h - bh * scale) * 0.5 - min_y * scale

    c.setLineWidth(0.75)
    for idx, pts in sampled_groups:
        if colors and idx < len(colors):
            r, g, b = colors[idx]
            c.setStrokeColorRGB(r / 255.0, g / 255.0, b / 255.0)
        else:
            c.setStrokeColorRGB(0.08, 0.28, 0.52)
        p = c.beginPath()
        p.moveTo(ox + pts[0].x * scale, oy + pts[0].y * scale)
        for pt in pts[1:]:
            p.lineTo(ox + pt.x * scale, oy + pt.y * scale)
        c.drawPath(p, stroke=1, fill=0)


def export_report_pdf(report: JobReportData, path: str | Path, job: Optional[Job] = None) -> Path:
    """Export a fabrication shop Job Card PDF with vector sheet layouts, DXF part figures, quantities, and layer names."""
    import datetime

    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(out), pagesize=A4)
    w, h = A4
    y = h - 36

    # Register bundled Barlow fonts for ReportLab PDF reports
    font_regular = "Helvetica"
    font_bold = "Helvetica-Bold"
    try:
        import sys
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont

        meipass = getattr(sys, "_MEIPASS", None)
        fonts_dir = (
            Path(meipass) / "assets" / "fonts"
            if meipass and (Path(meipass) / "assets" / "fonts").is_dir()
            else Path(__file__).resolve().parents[2] / "assets" / "fonts"
        )
        reg_ttf = fonts_dir / "Barlow-Regular.ttf"
        bold_ttf = fonts_dir / "Barlow-Bold.ttf"
        if reg_ttf.is_file():
            if "Barlow" not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont("Barlow", str(reg_ttf)))
            font_regular = "Barlow"
        if bold_ttf.is_file():
            if "Barlow-Bold" not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont("Barlow-Bold", str(bold_ttf)))
            font_bold = "Barlow-Bold"
        elif font_regular == "Barlow":
            font_bold = "Barlow"
    except Exception:
        pass

    def ensure_space(needed: float) -> None:
        nonlocal y
        if y - needed < 40:
            c.showPage()
            y = h - 36

    def line(text: str, bold: bool = False, size: int = 9, color=(0.1, 0.1, 0.1)) -> None:
        nonlocal y
        ensure_space(size + 6)
        c.setFillColorRGB(*color)
        c.setFont(font_bold if bold else font_regular, size)
        c.drawString(36, y, text)
        y -= size + 4

    # Title Banner
    line(f"SHOP JOB CARD — {report.job_name}", bold=True, size=14, color=(0.05, 0.18, 0.36))
    line(DISCLAIMER, bold=True, size=8, color=(0.65, 0.15, 0.10))
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    kerf_info = ""
    if job is not None:
        mp = job.machine_profile
        kerf_info = f" | Kerf: {'ON (' + f'{mp.kerf_width:.2f} mm)' if mp.kerf_enabled else 'OFF'} | Profile: {mp.name}"
    line(f"Generated: {now_str} | Sheets: {report.sheet_count} | Required: {report.total_required} | Nested: {report.total_nested}{kerf_info}", size=8.5)
    line(
        f"Overall Utilization: {report.overall_utilization_pct:.2f}% | "
        f"Total Cut Length: {report.total_cut_length_mm:.1f} mm | "
        f"Estimated Cutting Time: {report.estimated_time_str}",
        bold=True,
        size=9,
    )
    y -= 6

    # Per-Sheet Summary & Vector Sheet Layout Figure
    line("PER-SHEET SUMMARY & NESTED LAYOUT", bold=True, size=10, color=(0.05, 0.18, 0.36))
    for s in report.sheets:
        ensure_space(135 if job is not None else 18)
        line(
            f"Sheet {s.sheet_index} ({s.width_mm:.0f} x {s.height_mm:.0f} mm) — "
            f"Instances: {s.instance_count} | Util: {s.utilization_pct:.2f}% | "
            f"Cut: {s.cut_length_mm:.1f} mm | Pierces: {s.pierce_count} | Time: {s.estimated_time_str}",
            size=8.5,
        )
        if job is not None:
            sheet_obj = next((sh for sh in job.sheets if sh.id == s.sheet_id), None)
            if sheet_obj is not None:
                from core.geometry import LineSeg, Point2D

                box_w = w - 72
                box_h = 105
                box_y = y - box_h
                groups = [
                    [
                        LineSeg(Point2D(0, 0), Point2D(sheet_obj.width, 0)),
                        LineSeg(Point2D(sheet_obj.width, 0), Point2D(sheet_obj.width, sheet_obj.height)),
                        LineSeg(Point2D(sheet_obj.width, sheet_obj.height), Point2D(0, sheet_obj.height)),
                        LineSeg(Point2D(0, sheet_obj.height), Point2D(0, 0)),
                    ]
                ]
                colors = [(140, 145, 155)]
                for inst in job.instances_on_sheet(sheet_obj.id):
                    layer = job.layers.get(inst.layer_id)
                    col = layer.color_rgb if layer else (0, 120, 200)
                    # Darken very bright colors slightly for white PDF background
                    col = tuple(min(190, int(v)) for v in col)
                    for cnt in (inst.kerf_contours or inst.contours):
                        if cnt.primitives:
                            groups.append(cnt.primitives)
                            colors.append(col)
                _draw_primitives_box(c, groups, 36, box_y, box_w, box_h, colors=colors)
                y = box_y - 10

    y -= 4
    line("PART JOB CARDS (DXF FIGURES, QUANTITIES & LAYER NAMES)", bold=True, size=10, color=(0.05, 0.18, 0.36))
    y -= 2

    if job is not None:
        card_h = 74
        for r in report.part_rows:
            part = job.parts.get(r.part_id)
            if part is None:
                continue
            ensure_space(card_h + 8)
            card_y = y - card_h

            # Card border
            c.setStrokeColorRGB(0.70, 0.74, 0.80)
            c.setLineWidth(0.6)
            c.rect(36, card_y, w - 72, card_h, stroke=1, fill=0)

            # Left: DXF part vector figure
            thumb_w, thumb_h = 92, card_h - 10
            groups = [cnt.primitives for cnt in part.contours if cnt.primitives]
            _draw_primitives_box(c, groups, 42, card_y + 5, thumb_w, thumb_h)

            # Right: Part metadata + assigned layer names
            insts = sorted(
                [i for i in job.instances.values() if i.source_part_id == part.id],
                key=lambda i: i.instance_number,
            )
            layer_names = []
            for inst in insts:
                ly = job.layers.get(inst.layer_id)
                sh = next((sh.index for sh in job.sheets if sh.id == inst.sheet_id), None)
                lname = ly.name if ly else f"#{inst.instance_number}"
                layer_names.append(f"{lname} (S{sh})" if sh else lname)

            tx = 144
            ty = card_y + card_h - 14
            c.setFillColorRGB(0.05, 0.12, 0.25)
            c.setFont(font_bold, 9.5)
            c.drawString(tx, ty, f"{part.name}   |   Qty: {r.nested}/{r.required}")
            ty -= 12
            c.setFillColorRGB(0.15, 0.15, 0.15)
            c.setFont(font_regular, 8)
            c.drawString(
                tx,
                ty,
                f"DXF: {part.raw_dxf_filename or '-'}   |   Size: {part.width:.2f} x {part.height:.2f} mm   |   Area: {part.net_area:.1f} mm2   |   Perim: {part.perimeter:.1f} mm",
            )
            ty -= 11
            c.drawString(
                tx,
                ty,
                f"Material: {part.material or '-'}   |   Thickness: {part.thickness:.1f} mm   |   Contours: {len(part.contours)}   |   Status: {part.validation_status.upper()}",
            )
            ty -= 12
            layers_str = ", ".join(layer_names) if layer_names else "None"
            c.setFont(font_bold, 7.8)
            c.drawString(tx, ty, "Layers: ")
            c.setFont(font_regular, 7.8)
            # Wrap layer names cleanly across up to 2 lines
            max_chars = 78
            line1 = layers_str[:max_chars]
            line2 = layers_str[max_chars : max_chars * 2]
            if len(layers_str) > max_chars * 2:
                line2 = line2[:-3] + "..."
            c.drawString(tx + 34, ty, line1)
            if line2:
                ty -= 10
                c.drawString(tx + 34, ty, line2)

            y = card_y - 6
    else:
        for r in report.part_rows:
            line(f"  - {r.part_name}: req={r.required}, nested={r.nested}, mat={r.material or '-'}, thick={r.thickness:.1f} mm", size=8.5)

    if report.warnings:
        y -= 6
        line(f"WARNINGS ({len(report.warnings)})", bold=True, size=9.5, color=(0.65, 0.15, 0.10))
        for wn in report.warnings[:30]:
            line(f"  * {wn[:110]}", size=7.8)

    c.save()
    return out

