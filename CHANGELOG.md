# Changelog

All notable changes to **PlasmaNest** are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

### Added
- Optional checkboxes in **Export DXF** dialog to include or exclude **Sheet Boundary (`_SHEET`)** and **Sheet Margin (`_MARGIN`)** geometry/layers in exported DXFs.
- Native Windows **Save As** folder + file-name dialogs for `.nestjob` saving, `.dxf` exporting, and CSV/PDF reports — never auto-saving unnamed jobs as `UntitledJob`.
- **Multi-Face / Top-and-Bottom DXF Face Selector** on import (`ImportPreviewDialog`) and post-import (`Select Face / Contours...`): automatically detects 3D Z-planes (defaulting to Top Face only and excluding vertical connecting edges), DXF layer filtering, and interactive click-to-toggle contour selection with **Keep Selected Face Only**.
- Bundled official **Barlow** typography (`Regular`, `Medium`, `SemiBold`, `Bold`, `Italic` under SIL OFL in `assets/fonts/`) and enforced Barlow across all Qt UI widgets, dialogs, tooltips, CAD canvas labels, and ReportLab PDF Job Cards.
- GitHub version-control setup: `develop` integration branch, `.gitattributes`, `CHANGELOG.md`, GitHub Actions CI workflow (`.github/workflows/ci.yml`), PR/Issue templates, `CODEOWNERS`, and repository labels.

---

## [1.0.0] - 2026-12-16

### Added
- **DXF Import & Geometry Repair:** Exact curve import (`LINE`, `ARC`, `CIRCLE`, `ELLIPSE`, `SPLINE`, `LWPOLYLINE`, `POLYLINE`, `INSERT`), unit detection, and one-click auto-repair (duplicate removal, zero-length cleanup, small-gap closing).
- **Multi-Sheet Auto-Nesting:** Deterministic seed-based multi-sheet nesting with sheet presets, edge margins, part gaps, hole nesting, common-line cutting, keepout/defect zones, and accurate round-join boundary validation.
- **Laser & Plasma Cutting Modes:**
  - **Plasma mode:** Automatic kerf compensation and lead-in / lead-out generation.
  - **Laser mode:** Clean closed contours without lead-in / lead-out.
  - Live-toggleable **Microjoints (tabs)** and heat-spread sequencing.
- **Part-by-Part Cut Sequencing:** Cuts internal holes/cutouts before the outer contour for each part in both simulation and exported DXF entity order.
- **AutoCAD-Compatible DXF Export & Reporting:**
  - Audited AutoCAD-compatible DXF export (`$EXTNAMES = 1`, sanitized SolidWorks/CAD layer names, CCW normalized ellipses/arcs) and automated post-export verification.
  - CSV and PDF Job Card reports.
- **Interactive CAD Workspace (PySide6):**
  - **AutoCAD-style Interactive Rotate (`Ctrl+R`):** Both Noun-Verb (select part → Rotate) and Verb-Noun (Rotate → click part) workflows, center-of-rotation picking or **Use Part Center**, live mouse rotation (`Shift` 15° snap), exact degree input, and Undo/Redo.
  - **Multi-Sheet Preview (`Ctrl+Shift+V`):** Clickable sheet tabs and interactive **All Sheets** overview.
  - **Bidirectional Selection Sync:** Numbered Parts table synced live with nested canvas instances and Layers panel.
  - Direct **Save (`Ctrl+S`)** and **Save As (`Ctrl+Shift+S`)** for `.nestjob` files, crash recovery, drag-and-drop import, measure tool (`M`), cut-path simulation (`Space`), and PyInstaller Windows build script (`build_exe.ps1`).
