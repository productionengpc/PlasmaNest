"""Generate all DXF test fixtures in code so tests need no external CAD files."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Dict

import ezdxf


def _new_mm_doc() -> ezdxf.document.Drawing:
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # mm
    return doc


def make_rect_100x50(path: Path) -> Path:
    doc = _new_mm_doc()
    msp = doc.modelspace()
    msp.add_line((0, 0), (100, 0))
    msp.add_line((100, 0), (100, 50))
    msp.add_line((100, 50), (0, 50))
    msp.add_line((0, 50), (0, 0))
    doc.saveas(str(path))
    return path


def make_rect_with_holes(path: Path) -> Path:
    """100x50 rectangle with Ø10, Ø4, and Ø2 circular holes."""
    doc = _new_mm_doc()
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 50), (0, 50)], close=True)
    msp.add_circle((25, 25), radius=5.0)  # Ø10
    msp.add_circle((55, 25), radius=2.0)  # Ø4
    msp.add_circle((80, 25), radius=1.0)  # Ø2
    doc.saveas(str(path))
    return path


def make_l_bracket_arcs(path: Path) -> Path:
    """L-bracket outline with rounded arc corners."""
    doc = _new_mm_doc()
    msp = doc.modelspace()
    # Bottom edge: (10,0) -> (100,0)
    msp.add_line((10, 0), (100, 0))
    # Right edge: (100,0) -> (100,30)
    msp.add_line((100, 0), (100, 30))
    # Step top edge: (100,30) -> (40,30)
    msp.add_line((100, 30), (40, 30))
    # Inner fillet arc: center (40, 40), radius 10, from 270° to 180° (CW -> in DXF ARC is CCW 180->270)
    msp.add_arc((40, 40), radius=10.0, start_angle=180.0, end_angle=270.0)
    # Inner vertical: (30,40) -> (30,80)
    msp.add_line((30, 40), (30, 80))
    # Top edge: (30,80) -> (0,80)
    msp.add_line((30, 80), (0, 80))
    # Left edge: (0,80) -> (0,10)
    msp.add_line((0, 80), (0, 10))
    # Bottom-left corner arc: center (10, 10), radius 10, 180° to 270°
    msp.add_arc((10, 10), radius=10.0, start_angle=180.0, end_angle=270.0)
    doc.saveas(str(path))
    return path


def make_circle_50(path: Path) -> Path:
    doc = _new_mm_doc()
    msp = doc.modelspace()
    msp.add_circle((25, 25), radius=25.0)
    doc.saveas(str(path))
    return path


def make_bulge_polyline(path: Path) -> Path:
    """Stadium / obround slot shape using LWPOLYLINE bulges (100x40)."""
    doc = _new_mm_doc()
    msp = doc.modelspace()
    # Straight bottom (20,0)->(80,0), semicircle right bulge=1.0 to (80,40), straight top to (20,40), semicircle left bulge=1.0
    pts = [
        (20.0, 0.0, 0.0),
        (80.0, 0.0, 1.0),
        (80.0, 40.0, 0.0),
        (20.0, 40.0, 1.0),
    ]
    msp.add_lwpolyline(pts, format="xyb", close=True)
    doc.saveas(str(path))
    return path


def make_spline_outline(path: Path) -> Path:
    """Closed smooth cubic B-spline outline."""
    doc = _new_mm_doc()
    msp = doc.modelspace()
    fit_pts = [
        (0, 20),
        (20, 0),
        (60, 5),
        (80, 25),
        (65, 55),
        (20, 50),
        (0, 20),
    ]
    msp.add_spline(fit_pts)
    doc.saveas(str(path))
    return path


def make_broken_open_contour(path: Path) -> Path:
    """Rectangle missing one edge (open contour)."""
    doc = _new_mm_doc()
    msp = doc.modelspace()
    msp.add_line((0, 0), (100, 0))
    msp.add_line((100, 0), (100, 50))
    msp.add_line((100, 50), (0, 50))
    doc.saveas(str(path))
    return path


def make_broken_small_gap(path: Path) -> Path:
    """Rectangle with a 0.5 mm gap at one corner (repairable)."""
    doc = _new_mm_doc()
    msp = doc.modelspace()
    msp.add_line((0, 0), (100, 0))
    msp.add_line((100, 0), (100, 50))
    msp.add_line((100, 50), (0, 50))
    msp.add_line((0, 50), (0, 0.5))
    doc.saveas(str(path))
    return path


def make_broken_duplicate_line(path: Path) -> Path:
    doc = _new_mm_doc()
    msp = doc.modelspace()
    msp.add_line((0, 0), (100, 0))
    msp.add_line((0, 0), (100, 0))  # duplicate
    msp.add_line((100, 0), (100, 50))
    msp.add_line((100, 50), (0, 50))
    msp.add_line((0, 50), (0, 0))
    doc.saveas(str(path))
    return path


def make_broken_zero_length(path: Path) -> Path:
    doc = _new_mm_doc()
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 50), (0, 50)], close=True)
    msp.add_line((10, 10), (10, 10))  # zero length
    doc.saveas(str(path))
    return path


def make_broken_unsupported_entity(path: Path) -> Path:
    doc = _new_mm_doc()
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 50), (0, 50)], close=True)
    msp.add_text("PART NOTE", dxfattribs={"insert": (10, 20), "height": 5.0})
    msp.add_mtext("SECOND NOTE")
    doc.saveas(str(path))
    return path


def make_broken_unit_missing(path: Path) -> Path:
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 0  # unitless / missing
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 50), (0, 50)], close=True)
    doc.saveas(str(path))
    return path


def make_block_insert_rect(path: Path) -> Path:
    """Rectangle stored inside a DXF BLOCK and inserted via INSERT."""
    doc = _new_mm_doc()
    blk = doc.blocks.new(name="RECT_BLK")
    blk.add_lwpolyline([(0, 0), (80, 0), (80, 40), (0, 40)], close=True)
    msp = doc.modelspace()
    msp.add_blockref("RECT_BLK", insert=(10, 20))
    doc.saveas(str(path))
    return path


def make_all_fixtures(out_dir: Path) -> Dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    builders = {
        "rect_100x50": make_rect_100x50,
        "rect_with_holes": make_rect_with_holes,
        "l_bracket_arcs": make_l_bracket_arcs,
        "circle_50": make_circle_50,
        "bulge_polyline": make_bulge_polyline,
        "spline_outline": make_spline_outline,
        "broken_open_contour": make_broken_open_contour,
        "broken_small_gap": make_broken_small_gap,
        "broken_duplicate_line": make_broken_duplicate_line,
        "broken_zero_length": make_broken_zero_length,
        "broken_unsupported_entity": make_broken_unsupported_entity,
        "broken_unit_missing": make_broken_unit_missing,
        "block_insert_rect": make_block_insert_rect,
    }
    return {name: fn(out_dir / f"{name}.dxf") for name, fn in builders.items()}


if __name__ == "__main__":
    default_dir = Path(__file__).parent / "generated"
    files = make_all_fixtures(default_dir)
    print(f"Generated {len(files)} fixtures in {default_dir}")

