# Project Status

| Stage | Feature | Status | Evidence |
|---|---|---|---|
| 0 | Repo inspection & environment setup | done | `docs/INSPECTION.md`, `docs/DECISIONS.md`, `.venv` verified |
| 1 | Core data model (UUIDs, 3 geometry states) | done | `tests/test_core_no_qt.py` (enforces zero Qt in `core/`), `tests/test_a_single_part.py` |
| 1 | Layer naming & sanitization contract (`{PARTNAME}_{NNN}`) | done | `test_a_layer_name_sanitization_and_collision_rules` passed |
| 1 | DXF import, block explosion, chaining, validation & repairs | done | `test_a_rect_100x50_import_and_dimensions`, `test_a_rect_with_holes_classification_and_net_area`, `test_a_exact_curves_supported`, `test_a_broken_fixtures_produce_warnings_not_crashes` |
| 1 | Parts table & quantity-to-instances | done | `test_a_quantity_5_yields_5_unique_instances_and_layers` passed |
| 1 | Sheet config & `QGraphicsView` vector workspace | done | Headless Qt smoke test `FULL_UI_OK` (`MainWindow`, `VectorWorkspace`, `LayerPanel`, `ExportDxfDialog`) |
| 2 | Irregular nesting engine, multi-sheet overflow, determinism | done | `tests/test_d_nesting.py`: 15-job random property test (zero overlaps, zero OOB, placed == required), determinism, rotation/mirror guards |
| 2 | Worker process & <2s cancellation | done | `test_d_worker_process_and_cancellation` passed (cancel latency < 2.0s) |
| 2 | Manual edit & undo/redo (Command pattern) | done | `test_d_undo_redo_and_locked_instances` passed |
| 3 | Plasma leads (in/out), scrap/slug, collision reject, no-lead flag | done | `tests/test_e_leads.py` (3/3 passed; single-instance regen touches only that instance) |
| 3 | Kerf compensation, cut direction, small features, sequence | done | `tests/test_f_kerf_sequence.py` (2/2 passed; source hash unchanged after repeated kerf; collapsed hole omitted & reported) |
| 4 | Layer panel, DXF export, manifest & export verifier | done | `tests/test_b_export_single.py`, `tests/test_c_export_multi.py`, `tests/test_g_layer_ops_and_verifier.py` (4/4 passed; verifier fails on all 4 deliberate corruptions) |
| 5 | Jobs (`.nestjob`), atomic saves, autosave, crash recovery, part library, batch import | done | `tests/test_h_recovery.py` (3/3 passed; real child-process `os._exit(9)` crash recovery verified) |
| 6 | Common-line cutting, microjoints, heat spread & skeleton stability, keep-outs/defects, remnants, marking, hole nesting | done | `tests/test_stage6_advanced.py` (5/5 passed; layer contract & export verifier pass with each enabled) |
| 7 | CutOp simulation (rapids vs cuts, play/pause/stop/step) | done | `test_stage7_simulation_matches_cutop_order` passed |
| 7 | CSV & PDF reports (reconciled with manifest, time policy) | done | `test_stage7_reports_reconcile_with_manifest_and_time_policy` passed |
| 7 | Machine profile JSON & abstract PostProcessor interface | done | `profiles/example_plasma.json` ("Example — edit before use"), `test_stage7_postprocessor_interface_is_abstract` passed |
| 7 | Performance target (100 instances / 10 parts on 2500×1250) | done | `test_stage7_performance_100_instances_10_distinct_parts`: **11.76 s** (< 15.0 s limit), 1 sheet, 0 overlaps, 0 OOB |
| 7 | Packaged standalone Windows `.exe` | done | Built `dist/PlasmaNest/PlasmaNest.exe` via `build_exe.ps1` and verified offline `--smoke-test` |

## Full Regression Summary
- Total automated tests: **34 passed, 0 failed** (`pytest -v` in 21.82s).
- Measured performance: 100 instances across 10 distinct parts nested in **11.76 s** on 2500×1250 mm sheet series.
- Measured cancellation: `< 2.0 s` via `multiprocessing.Event`.
