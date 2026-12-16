"""Enforce architectural rule: core package must never import Qt / PySide6."""

from __future__ import annotations

import ast
from pathlib import Path


FORBIDDEN_PREFIXES = ("PySide6", "PyQt5", "PyQt6", "shiboken6", "qtpy")


def test_core_imports_no_qt():
    core_root = Path(__file__).resolve().parent.parent / "core"
    assert core_root.exists()
    violations = []
    for py_file in core_root.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith(FORBIDDEN_PREFIXES):
                        violations.append(f"{py_file}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.startswith(FORBIDDEN_PREFIXES):
                    violations.append(f"{py_file}: from {node.module} import ...")
    assert not violations, f"Qt imports found in core/: {violations}"

