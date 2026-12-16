## Summary
<!-- Briefly describe what this PR changes and why -->

## Related Issue
<!-- Closes #... -->

## Type of Change
- [ ] Bug fix
- [ ] New feature
- [ ] DXF / AutoCAD export compatibility
- [ ] UI / CAD workspace improvement
- [ ] Documentation / CI / tooling

## Verification Checklist
- [ ] `pytest -q` passes locally (with `QT_QPA_PLATFORM=offscreen` or GUI)
- [ ] `core/` remains strictly Qt-free (`tests/test_core_no_qt.py`)
- [ ] Updated `CHANGELOG.md` under `[Unreleased]`
- [ ] Tested DXF export & UI workflow if applicable
