# PlasmaNest

[![PlasmaNest CI](https://github.com/productionengpc/PlasmaNest/actions/workflows/ci.yml/badge.svg)](https://github.com/productionengpc/PlasmaNest/actions/workflows/ci.yml)

An offline Windows desktop **2D DXF nesting and plasma/laser cutting preparation** application built with Python, PySide6, `ezdxf`, `shapely`, `pyclipper`, and `reportlab` — styled end-to-end with bundled **Barlow** typography.

PlasmaNest bridges the gap between CAD flat-pattern exports and shop-floor CNC plasma/laser tables: import messy or multi-face DXFs, repair open contours, nest parts deterministically across multiple sheets, generate kerf/leads/microjoints with holes-before-perimeter sequencing, simulate the toolpath, and export AutoCAD-audited (`AUDIT` = 0 errors) sheet DXFs and operator PDF Job Cards.

---

## Key Features

### 1. DXF Import, 3D Face Selection & Geometry Repair
- **Full Entity Support:** Imports `LINE`, `ARC`, `CIRCLE`, `ELLIPSE`, `SPLINE`, `LWPOLYLINE`, `POLYLINE`, and `INSERT` (blocks) with exact curve fidelity and unit detection.
- **Multi-Face / 3D DXF Face Selector:** Automatically detects 3D Z-planes on import (`ImportPreviewDialog`) and post-import (**Select Face / Contours...**), defaulting to the Top Face, excluding vertical connecting edges, filtering by DXF layer, and allowing click-to-toggle contour selection with **Keep Selected Face Only**.
- **One-Click Auto-Repair:** Cleans duplicate entities, removes zero-length segments, and closes small contour gaps with live validation diagnostics.

### 2. Automated Multi-Sheet Nesting
- **Deterministic Packing Engine:** Reproducible seed-based multi-sheet nesting with configurable sheet presets, edge margins, part-to-part gaps, hole nesting (small parts inside cutouts), common-line cutting, and keepout/defect zones.
- **Accurate Boundary Validation:** Uses round-join polygon offsetting (`pyclipper` / `shapely`) to prevent overlaps or out-of-sheet placements.

### 3. Plasma & Laser Process Preparation
- **Plasma Mode:** Automatically generates kerf width compensation and configurable lead-in / lead-out geometry.
- **Laser Mode:** Produces clean closed cutting contours without lead-ins/lead-outs.
- **Advanced Shop Controls:** Live-toggleable **Microjoints (tabs)** to prevent tip-ups and **heat-spread sequencing** to minimize thermal warpage.
- **Part-by-Part Cut Sequencing:** Guarantees **internal holes and cutouts are always cut before the outer perimeter** in both visual simulation and exported DXF entity order.

### 4. Interactive CAD Workspace & Keyboard Shortcuts
- **AutoCAD-Style Interactive Rotate (`Ctrl+R`):** Supports both *Noun-Verb* (select part → Rotate) and *Verb-Noun* (Rotate → click part), custom center-of-rotation picking or **Use Part Center**, live mouse rotation (`Shift` = 15° snap), exact numeric angle entry, and single-step Undo/Redo.
- **Multi-Sheet Preview (`Ctrl+Shift+V`):** Switch between individual sheet tabs or inspect the interactive **All Sheets** overview.
- **Bidirectional Selection Sync:** Selecting a part in the numbered Parts list highlights its nested instance(s) on the canvas and Layers panel (and vice versa).
- **Cut Simulation & Measurement:** Real-time toolpath animation, point-to-point distance measurement, drag-and-drop DXF import, and atomic `.nestjob` crash recovery.

| Shortcut | Action |
|---|---|
| `Ctrl+S` / `Ctrl+Shift+S` | Save / Save As `.nestjob` (native Windows dialog) |
| `Ctrl+Z` / `Ctrl+Y` | Undo / Redo |
| `Ctrl+R` | Interactive Rotate (`Shift` snaps in 15° increments) |
| `Ctrl+Shift+V` | Toggle Multi-Sheet Preview / All Sheets overview |
| `M` | Measure distance tool |
| `Space` | Play / Pause cut-path simulation |

### 5. AutoCAD-Compatible DXF Export & Operator Reports
- **Audited Sheet DXFs:** Exports clean AutoCAD-compatible DXFs (`$EXTNAMES = 1`, sanitized SolidWorks/CAD per-instance layer names, CCW-normalized arcs/ellipses) verified by an automated post-export verifier (`core/dxf_io/verifier.py`).
- **Configurable Reference Layers:** Optional checkboxes in the **Export DXF** dialog to include or exclude **Sheet Boundary (`_SHEET`)** and **Sheet Margin (`_MARGIN`)** layers.
- **Operator Job Cards & CSV Exports:** Generates **Barlow**-styled PDF Job Cards (`reportlab`) and CSV cut summaries via native Windows **Save As** dialogs.

---

## Requirements

- **OS:** Windows 10 / 11 (64-bit)
- **Python:** 3.11+ (tested on Python 3.13)
- **Runtime Dependencies (`requirements.txt`):**
  - `PySide6>=6.7`
  - `ezdxf>=1.3`
  - `shapely>=2.0`
  - `pyclipper>=1.3`
  - `reportlab>=4.0`
- **Dev / Packaging Dependencies:** `pytest>=8.0`, `pyinstaller>=6.0`

---

## Quick Start

```powershell
# 1. Clone the repository
git clone https://github.com/productionengpc/PlasmaNest.git
cd PlasmaNest

# 2. Create and activate a virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 3. Install dependencies
pip install -r requirements.txt

# 4. Launch PlasmaNest
python main.py
```

---

## Running Tests

The test suite covers DXF import/repair, multi-sheet nesting, kerf/leads/sequencing, layer ops, post-export DXF verification, crash recovery, interactive rotation, face selection, Barlow typography, and Qt-free core isolation:

```powershell
pytest -q
```

---

## Building the Standalone Windows Executable

Package PlasmaNest as an offline Windows application (including bundled `profiles/` and Barlow `assets/` fonts) with PyInstaller:

```powershell
.\build_exe.ps1
```

Output executable: `dist\PlasmaNest\PlasmaNest.exe`.

---

## Architecture & Project Structure

PlasmaNest strictly separates pure geometry/CAM logic (`core/`, zero Qt imports — verified by `tests/test_core_no_qt.py`) from the desktop interface (`app/`):

```text
PlasmaNest/
├── main.py                      # Application entry point
├── build_exe.ps1                # Standalone Windows PyInstaller build script
├── PlasmaNest.spec              # PyInstaller specification
├── profiles/
│   └── example_plasma.json      # Example machine/kerf/lead profile
├── assets/fonts/                # Bundled Barlow font family (SIL OFL)
├── core/                        # Pure Python, Qt-free geometry & CAM engine
│   ├── geometry.py              # Contour math, offsetting & polygon utilities
│   ├── models.py                # Part, sheet, placement & job data models
│   ├── layers.py                # Layer sanitization & DXF layer rules
│   ├── parts.py                 # Part management & face filtering
│   ├── commands.py              # Undo/Redo command stack
│   ├── profiles.py              # Machine profile loader
│   ├── simulation.py            # Cut-path simulation engine
│   ├── dxf_io/                  # importer.py, exporter.py, verifier.py
│   ├── nesting/                 # engine.py (multi-sheet packer), worker.py
│   ├── plasma/                  # kerf.py, leads.py, sequence.py, features.py, advanced.py
│   ├── postprocessors/          # Post-processor hooks
│   └── reports/                 # Barlow PDF Job Card & CSV generators
├── app/                         # PySide6 Desktop UI & Job Persistence
│   ├── ui/                      # main_window.py, workspace.py, dialogs, layer_panel.py, theme.py
│   └── jobs/                    # storage.py (.nestjob), library.py, recovery.py
├── docs/                        # Architecture & design decision notes (DECISIONS, INSPECTION, STATUS)
└── tests/                       # Automated pytest suite & generated DXF fixtures
```

---

## Version Control & CI

- **`main`** — Production-ready tagged releases (see [CHANGELOG.md](CHANGELOG.md)).
- **`develop`** — Integration branch for upcoming features and fixes.
- **GitHub Actions CI (`.github/workflows/ci.yml`)** — Runs on `windows-latest` with Python 3.13 (`QT_QPA_PLATFORM=offscreen`), byte-compiling all sources and executing `pytest -q` on every push and PR.
