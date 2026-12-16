# PlasmaNest

[![PlasmaNest CI](https://github.com/productionengpc/PlasmaNest/actions/workflows/ci.yml/badge.svg)](https://github.com/productionengpc/PlasmaNest/actions/workflows/ci.yml)

An offline Windows desktop **DXF nesting and plasma/laser cutting preparation** application built with Python, PySide6, `ezdxf`, `shapely`, `pyclipper`, and `reportlab`.

## Features

- **DXF Import & Geometry Repair:** Import DXF parts (lines, arcs, circles, ellipses, splines, polylines), preview dimensions & validation status, and auto-repair duplicate entities, zero-length segments, and small gaps.
- **Automated Multi-Sheet Nesting:** Pack parts across one or more sheets with configurable sheet presets, edge margins, part gaps, hole nesting, common-line cutting, and deterministic seed control.
- **Laser & Plasma Process Modes:**
  - **Plasma mode:** Generates kerf compensation and lead-in / lead-out geometry by default.
  - **Laser mode:** Produces clean closed contours with no lead-in / lead-out required.
  - Optional live-toggled **Microjoints (tabs)** and heat-spread sequencing.
- **Part-by-Part Cut Sequencing:** Orders contours per part so **internal holes/cutouts are always cut before the outer perimeter**, both in cut simulation and in exported DXF entity order.
- **AutoCAD-Compatible DXF Export & Reports:**
  - Exports clean, AutoCAD-audited (`AUDIT` = 0 errors) sheet DXFs with sanitized per-instance layer names (`$EXTNAMES = 1`) and exact curve fidelity.
  - Generates CSV and PDF Job Cards / reports.
- **Interactive CAD Canvas:**
  - **AutoCAD-style Interactive Rotate (`Ctrl+R`):** Supports both *select part → Rotate* and *Rotate → click part*, center-of-rotation picking (or **Use Part Center**), live mouse rotation (`Shift` = 15° snap), exact degree input, and single-step Undo/Redo.
  - **Multi-Sheet Preview (`Ctrl+Shift+V`):** Clickable sheet tabs plus an interactive **All Sheets** overview.
  - **Bidirectional Selection Sync:** Selecting a part in the numbered Parts list highlights its nested instance(s) on the canvas (and vice versa).
  - Direct **Save (`Ctrl+S`)** & **Save As (`Ctrl+Shift+S`)** for `.nestjob` files, drag-and-drop import, measure tool (`M`), cut-path simulation (`Space`), and full Undo/Redo (`Ctrl+Z` / `Ctrl+Y`).

## Requirements

- Python 3.11+ (tested on Python 3.13 on Windows 11)
- Dependencies listed in `requirements.txt`:
  - `PySide6`
  - `ezdxf`
  - `shapely`
  - `pyclipper`
  - `reportlab`

## Quick Start

```powershell
# Create and activate a virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# Install dependencies
pip install -r requirements.txt

# Run the application
python main.py
```

## Running Tests

```powershell
pytest -q
```

## Building the Windows Executable

```powershell
.\build_exe.ps1
```

This bundles a standalone Windows build at `dist\PlasmaNest\PlasmaNest.exe`.

## Project Structure

- `main.py` — Application entry point
- `core/` — Qt-free geometry, DXF I/O, nesting engine, kerf/lead/sequence plasma prep, profiles, reports, and simulation
- `app/` — PySide6 UI (vector workspace, dialogs, layer panel, main window) and atomic `.nestjob` persistence
- `profiles/` — Example machine profile JSON
- `docs/` — Architecture notes and design decisions
- `tests/` — Unit, geometry, DXF export verification, and Qt UI tests

## Version Control & Release Workflow

- **`main`** — Production-ready releases tagged with semantic versions (`v1.0.0`, `v1.1.0`, …).
- **`develop`** — Integration branch for new features and fixes before merging into `main`.
- **CI** — GitHub Actions (`.github/workflows/ci.yml`) automatically byte-compiles and runs the full `pytest` suite on Windows for every push and pull request to `main` and `develop`.
- See [CHANGELOG.md](CHANGELOG.md) for release history.
