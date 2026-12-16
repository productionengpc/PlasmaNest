# Architectural & Design Decisions

| Date | Topic | Decision | Reasoning |
|---|---|---|---|
| 2026-12-01 | Tech stack | Python 3.13 + PySide6 + ezdxf + Shapely 2.x + pyclipper + pytest + PyInstaller | Repo was empty; adopted the stated default stack. |
| 2026-12-01 | PDF generation | Use `reportlab` inside `core.reports` | Keeps `core` 100% free of Qt imports while producing offline PDF reports. |
| 2026-12-01 | Internal units | Double-precision millimetres (`mm`); convert from `$INSUNITS`; default to `mm` if missing (recorded on part) | Matches geometry rules and avoids silent unit distortion. |
| 2026-12-01 | Polygon approximation | Outward-conservative chord approximation (default tolerance `0.1 mm`) via outward buffering/expansion so polygon is never smaller than exact curve | Guarantees collision checks never underestimate part extent. |
| 2026-12-01 | Entity linking | Link all entities by stable UUIDs (`SourcePart`, `PartInstance`, `Contour`, `Lead`, `CutOp`); write `NESTAPP` XDATA on every exported DXF entity | Ensures layer renames never break identity and roles are machine-readable without relying on layer names. |
| 2026-12-01 | Kerf compensation | Derive cutting paths from `source` geometry via `pyclipper` (integer-scaled 1e4 µm resolution) and validate against self-intersection/collapse | Never mutates source geometry and never compounds offsets. |
| 2026-12-01 | Nesting worker | Run nesting in a `multiprocessing` worker (with queue progress & cancel event) | Keeps Qt UI thread responsive and enforces cancellation within 2 seconds. |
| 2026-12-01 | Machine profile | Ship one JSON profile (`profiles/example_plasma.json`) labeled `"Example — edit before use"` with no hardcoded shop values in code | Enforces no hardcoded machine/material values while allowing out-of-the-box testing. |
| 2026-12-01 | Export DXF version | Default to DXF R2010 (`AC1024`) in `ezdxf` | Widely supported by AutoCAD and supports full layer states, TrueColor/ACI, and XDATA cleanly. |

