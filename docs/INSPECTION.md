# Repository Inspection

## Existing Workspace State
- Directory: `d:\Ajay Oli\DXF to Pronest file`
- Contents at inspection: **Empty directory** (no source files, no configuration files, no tests, no git repository).

## Host Environment
- OS: Windows
- Python: 3.13.14 (Microsoft Store package)
- Virtual environment: `.venv` created in workspace root.

## Selected Stack (Default per specification)
Because the repository was empty, we adopt the specified default stack:
- **Language**: Python 3.13 (compatible with 3.11+)
- **UI**: PySide6 (`QGraphicsView` vector workspace)
- **DXF I/O**: `ezdxf`
- **Geometry & Polygon Operations**: `shapely` 2.x, `pyclipper`
- **Reports**: `reportlab` (PDF) and Python `csv` (CSV), keeping `core` strictly Qt-free
- **Testing**: `pytest`
- **Packaging**: `PyInstaller`

## Package Structure
- `core/` (no Qt imports, enforced by test):
  - `core.models` — UUID-based domain model (`SourcePart`, `PartInstance`, `Contour`, `Lead`, `CutOp`, `Sheet`, `MachineProfile`, `Job`)
  - `core.geometry` — exact curve primitives (`LineSeg`, `ArcSeg`, `CircleSeg`, `SplineSeg`, `EllipseSeg`), rigid transforms, outward-conservative polygonization, containment/area/bbox
  - `core.dxf_io` — DXF reader (with block explosion, `$INSUNITS` handling, contour chaining, validation, user-triggered repairs), DXF writer (with per-instance layers, XDATA `NESTAPP`, global `_` layers), manifest writer, and export verifier
  - `core.parts` — part management, quantity-to-instances lifecycle
  - `core.layers` — layer naming/sanitization contract (`{PARTNAME}_{NNN}`), layer state operations by instance ID
  - `core.nesting` — NFP/IFP-based irregular-shape nesting engine, local search, multi-sheet overflow, exact-geometry final pass, multiprocessing worker
  - `core.plasma` — cut direction convention, lead-in/lead-out scoring & collision rejection, kerf compensation (pyclipper + validation), small-feature detection, cut sequence, common-line, microjoints, heat management
  - `core.reports` — job & per-sheet CSV and PDF reports
  - `core.postprocessors` — abstract postprocessor interface only
- `app/`:
  - `app.jobs` — `.nestjob` zip persistence, atomic saves, autosave, crash recovery, revision history, part library
  - `app.ui` — PySide6 desktop window, vector workspace, parts/layers/properties panels, dialogs, simulation player

## What Works / Gaps
- Nothing existed prior to this build; all stages 1–7 are being built from scratch following the staged exit criteria.

